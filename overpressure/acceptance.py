# SPDX-License-Identifier: Unlicense
"""The acceptance runner's scaffolding (since 1.16): bounded, serial-bound runs on one headset, every step recorded.

    overpressure --device CODENAME hwtest preflight|flash-run ...

The preflight runs the stage-1 root's programs on the maker's system from adb's shell. flash-run identifies the stock
headset, pins its stock boot image from the verified backup, flashes this run's test boot image (the stage-1 image
with the run's key and deadlines), logs in with the run's proof, checks the shell, read-only storage and the
readback, fetches the diagnostics, and always brings the headset back to its maker's system with stock boot
restored. Evidence and result.json go to a new folder. A headset's runner derives from AcceptanceRunner: its words
and paths (FINGERPRINT, STOCK, PREFLIGHT_HOOK, STATUS_MARKER, REBOOT), its bootloader's authorization, and its own
checks of the installed system.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import ipaddress
import json
import re
import shutil
import sys
import tarfile
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from . import CODE, REPO, android, bootimg, contract, evidence, qualcomm, stage1, windows_ncm
from . import backup as backups
from .evidence import require, utc
from .storage import data_device, validate_mounts, validate_storage

if TYPE_CHECKING:
    from collections.abc import Callable

#: The boot image header versions whose fields the stock and test images are compared by.
MAX_HEADER_VERSION = 2
#: What the maker's system shows to identify the headset, one line each.
IDENTITY_COMMANDS = (
    "getprop ro.build.fingerprint",
    "getprop ro.oem.state",
    "cat /sys/devices/soc0/serial_number",
    "getprop sys.boot_completed",
)
#: What stage 1 shows to prove it is this test run on this headset: the run ID and the SoC serial.
STAGE1_PROOF = (contract.TEST_RUN, "/sys/devices/soc0/serial_number")
PROOF_COMMAND = "; ".join(f"cat {path}" for path in STAGE1_PROOF)
prepare_image = stage1.prepare_image


def proven(output: str, run_id: str, chip_id: int) -> bool:
    """Tell whether stage 1's answer to PROOF_COMMAND is run @p run_id's on the headset with SoC ID @p chip_id."""
    lines = output.splitlines()
    return len(lines) == len(STAGE1_PROOF) and lines[0] == run_id and qualcomm.chip_id(lines[1]) == chip_id


def validate_preflight(output: str) -> None:
    """Refuse a preflight output without exactly one summary of only passed checks."""
    summaries = re.findall(r"^PREFLIGHT: (\d+) passed, (\d+) failed\s*$", output, re.MULTILINE)
    require(
        len(summaries) == 1 and int(summaries[0][0]) > 0 and int(summaries[0][1]) == 0,
        "Preflight failed or did not produce a complete result",
    )


def validate_report(data: bytes, run_id: str) -> None:
    """Refuse a hardware report that lacks a member, or comes from another boot."""
    # Inspect members without extracting device-controlled archive paths.
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for name in ("report/summary.txt", "report/system.txt", "report/dmesg.txt"):
            member = archive.getmember(name)
            require(member.isfile() and 0 < member.size <= 16 * 1024 * 1024, f"Invalid report member: {name}")
            reader = archive.extractfile(member)
            if reader is None:
                msg = f"Invalid report member: {name}"
                raise ValueError(msg)
            payload = reader.read()
            if name == "report/system.txt":
                require(run_id.encode() in payload, "HTTP report is from a different boot")


def manifest_archive_sha256(archive: Path, prefix: str) -> str | None:
    """Return the archive's SHA-256 its build's manifest records, None without a manifest."""
    try:
        manifest = json.loads(archive.with_name(f"{prefix}-userspace.manifest.json").read_text(encoding="utf-8"))
        return str(manifest["archive"]["sha256"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def userspace_state(archive: Path, prefix: str) -> dict:
    """Return the archive's identity and the features its manifest says it contains.

    The archive itself is checked against the manifest while it is there; build-system-image.sh
    removes it once the system image is built, and the manifest stays.
    """
    manifest = json.loads(archive.with_name(f"{prefix}-userspace.manifest.json").read_text(encoding="utf-8"))
    digest = manifest.get("archive", {}).get("sha256")
    if archive.is_file():
        require(
            hashlib.sha256(archive.read_bytes()).hexdigest() == digest, "Userspace archive does not match its manifest"
        )
    packages = manifest.get("packages", {})
    # The stock system's files are on the headset (its install writes them): the image links to them. An image
    # from before carried them itself, or went without.
    linked = bool(manifest.get("stock_links"))
    return {
        "archive": str(archive.resolve()),
        "sha256": digest,
        "bytes": manifest.get("archive", {}).get("bytes"),
        "packages": len(packages),
        "systemd": packages.get("systemd"),
        "gpu_firmware": linked or bool(manifest.get("gpu_firmware")),
        "sensor_data": linked or bool(manifest.get("sensor_data")),
        "steamvr": "deckard-steamvr-rel" in packages,
    }


def prepare_restore_image(backup: Path, folder: Path, serial: str, identity: dict, image: Path) -> dict:
    """Copy the verified stock boot image into the results, after checking the test image against it."""
    require(
        backup.resolve() not in (folder.resolve(), *folder.resolve().parents),
        "Test results must be outside the immutable backup directory",
    )
    manifest = backups.verified_backup(backup)
    saved = manifest.get("identity", {})
    require(
        saved.get("serial") == serial and all(saved.get(key) == value for key, value in identity.items()),
        "Backup identity does not match this headset and firmware",
    )
    names = [
        name
        for name in manifest["files"]
        if re.fullmatch(r"boot(?:_[ab])?", Path(name).stem) and Path(name).suffix in (".bin", ".img")
    ]
    require(
        len(names) == 1 and Path(names[0]).stem == "boot",
        "Flash tests require exactly one original, non-slotted boot partition",
    )
    original = backup / names[0]
    expected = manifest["files"][names[0]]
    require(image.stat().st_size <= expected["size"], "Test image exceeds the boot partition")
    stock, test = bootimg.parse(original.read_bytes()), bootimg.parse(image.read_bytes())
    require(
        stock.header_version <= MAX_HEADER_VERSION and stock.id == stock.compute_id(), "Stock boot checksum mismatch"
    )
    for field in (
        "header_version",
        "page_size",
        "kernel",
        "second",
        "recovery_dtbo",
        "dtb",
        "name",
        "os_version",
        "kernel_addr",
        "ramdisk_addr",
        "second_addr",
        "tags_addr",
        "dtb_addr",
    ):
        require(getattr(stock, field) == getattr(test, field), f"The image differs from the backed-up stock {field}")
    target = folder / "stock-boot.img"
    with original.open("rb") as source, target.open("xb") as output:
        shutil.copyfileobj(source, output)
    require(backups.digest(target) == expected, "Restoration copy differs from the verified backup")
    return {"source": str(original.resolve()), "path": str(target.resolve()), **expected}


def system_counted_read_only(mounts: str, storage: str, system: str) -> tuple[str, str]:
    """Return /proc/mounts and the block inventory with the writable system image counted read-only.

    steamos-readonly disable makes the root, the image in super (@p system, /dev/sda7, which the headset
    confirmed is the root's device), writable until enable or the next upgrade (docs/userspace.md#a-writable-system).
    The root is one mount of a device (/proc/mounts names it /dev/root or by its node); every other device and mount
    is then checked by the storage policy as always.
    """
    name = system.removeprefix("/dev/")
    rows = [line.split() for line in mounts.splitlines()]
    roots = [row for row in rows if len(row) > 1 and row[1] == "/"]
    require(
        len(roots) == 1 and roots[0][0] in ("/dev/root", f"/dev/{name}"),
        "The writable system's root is not the system image in super",
    )
    view = []
    for row in rows:
        if row in roots:
            options = ["ro" if option == "rw" else option for option in row[3].split(",")]
            row = [*row[:3], ",".join(options), *row[4:]]  # noqa: PLW2901  # the root's copy, counted read-only
        view.append(" ".join(row))
    blocks = [f"BLOCK {name} 1" if line.split()[:2] == ["BLOCK", name] else line for line in storage.splitlines()]
    return "\n".join(view), "\n".join(blocks)


class AcceptanceRunner(evidence.Runner):
    """The bounded acceptance run on one headset: every step recorded, the headset always brought back."""

    #: The maker's system's fingerprint of this headset (a regular expression), its name and the headset's in words.
    FINGERPRINT: ClassVar[str] = r"\S+"
    STOCK: ClassVar[str] = "the stock system"
    NAME: ClassVar[str] = "the headset this runner checks"
    #: The headset's image prefix, the preflight (overpressure's) and the headset's hook for it (its own checks and
    #: facts: headset_checks, headset_facts), its status page's mark and its maintenance system's restart program.
    PREFIX: ClassVar[str] = "overpressure"
    PREFLIGHT_SCRIPT: ClassVar[Path] = CODE / "overpressure" / "preflight-device.sh"
    PREFLIGHT_HOOK: ClassVar[Path | None] = None
    STATUS_MARKER: ClassVar[bytes] = b"overpressure"
    REBOOT: ClassVar[str] = "reboot"

    def authorization(self, chip_id: int) -> list[str]:  # noqa: ARG002  # a headset's own uses it
        """Return the bootloader's per-session authorization for a write (fastboot's words); none by default."""
        return []

    def __init__(self, args: argparse.Namespace) -> None:
        """Start a run with the command line's @p args; its results go to a new folder."""
        self.args = args
        #: The installer's check: controllers SteamVR does not see and missed performance limits only warn.
        self.installer_check = False
        folder = args.out.resolve()
        self.flash_mode = args.command == "flash-run"
        if self.flash_mode:
            require(
                args.backup.resolve() not in (folder, *folder.parents),
                "Test results must be outside the immutable backup directory",
            )
        super().__init__(folder)
        self.run_id = uuid.uuid4().hex
        self.result = {
            "schema": 1,
            "run_id": self.run_id,
            "started": utc(),
            "status": "running",
            "serial": args.serial,
            "checks": [],
            "recovery": "not_needed",
        }
        self.moved = False
        self.boot_attempted = False
        self.authenticated = False
        self.ncm_initialized = False
        self.baseline: dict[str, Any] | None = None
        self.boot_dirty = False
        self.result.update(boot_restore="not_needed", boot_restore_required=False)
        self.save()

    def adb(self, *words: str, timeout: float = 30) -> str:
        """Run adb on the selected headset; return its output."""
        return self.command([self.args.adb, "-s", self.args.serial, *words], timeout)

    def fastboot(self, *words: str, timeout: float = 30) -> str:
        """Run fastboot on the selected headset; return its output."""
        return self.command([self.args.fastboot, "-s", self.args.fastboot_serial or self.args.serial, *words], timeout)

    def ssh(self, command: str, timeout: float = 30) -> str:
        """Run @p command on stage 1 with this run's key, host keys pinned on first use; return its output."""
        return self.command(
            [
                self.args.ssh,
                "-F",
                self.folder / "ssh_config",
                "-i",
                self.folder / "id_ed25519",
                "-o",
                "BatchMode=yes",
                "-o",
                "IdentitiesOnly=yes",
                "-o",
                "ConnectTimeout=5",
                "-o",
                "StrictHostKeyChecking=accept-new",
                "-o",
                f'UserKnownHostsFile="{(self.folder / "known_hosts").as_posix()}"',
                "-o",
                f'GlobalKnownHostsFile="{(self.folder / "known_hosts").as_posix()}"',
                f"root@{self.args.host}",
                command,
            ],
            timeout,
        )

    def identity(self, timeout: float = 30) -> dict[str, Any]:
        """Return the identity of the booted the stock system: its fingerprint, OEM state and SoC ID."""
        output = self.adb("shell", "; ".join(IDENTITY_COMMANDS), timeout=timeout)
        lines = output.splitlines()
        booted = len(lines) == len(IDENTITY_COMMANDS) and lines[3].strip() == "1"
        require(booted, f"{self.STOCK} has not completed boot")
        require(
            re.fullmatch(self.FINGERPRINT, lines[0]),
            f"Selected device is not {self.NAME}",
        )
        return {"fingerprint": lines[0], "oem_state": lines[1], "chip_id": qualcomm.chip_id(lines[2])}

    def preflight(self, rootfs: Path) -> None:
        """Run the stage-1 root's programs on the stock system from adb shell, without root; remove them after."""
        remote = f"/data/local/tmp/{self.PREFIX}-stage1-{self.run_id}"
        try:
            self.adb("shell", f"mkdir -p {remote}")
            self.adb("push", str(rootfs), remote + "/rootfs.tar", timeout=180)
            self.adb("push", str(self.PREFLIGHT_SCRIPT), remote + "/preflight.sh")
            if self.PREFLIGHT_HOOK is not None:
                self.adb("push", str(self.PREFLIGHT_HOOK), remote + "/hook.sh")
            run = f"OP_PREFLIGHT_DIR={remote} OP_REBOOT={self.REBOOT} sh {remote}/preflight.sh"
            output = self.adb("shell", run, timeout=300)
            (self.folder / "preflight.txt").write_text(output + "\n", encoding="utf-8")
            validate_preflight(output)
        finally:
            self.adb("shell", f"rm -rf {remote}")

    def prepare(self) -> None:
        """Make this run's SSH key and configuration and its test boot image."""
        if getattr(self.args, "windows_ncm_python", None):
            readiness = json.loads(self.command(windows_ncm.command(self.args.windows_ncm_python), timeout=15))
            require(readiness.get("status") == "ready", "Windows NCM helper is not ready")
            self.result["windows_ncm"] = readiness
        self.command([self.args.ssh_keygen, "-q", "-t", "ed25519", "-N", "", "-f", self.folder / "id_ed25519"])
        (self.folder / "ssh_config").write_text(
            f"Host {self.PREFIX}\n  HostName {self.args.host}\n  User root\n"
            f'  IdentityFile "{(self.folder / "id_ed25519").as_posix()}"\n'
            "  IdentitiesOnly yes\n  BatchMode yes\n  ConnectTimeout 5\n  StrictHostKeyChecking yes\n"
            f'  UserKnownHostsFile "{(self.folder / "known_hosts").as_posix()}"\n'
            f'  GlobalKnownHostsFile "{(self.folder / "known_hosts").as_posix()}"\n',
            encoding="utf-8",
        )
        self.result.update(
            prepare_image(
                self.args.image,
                self.folder,
                self.run_id,
                (self.folder / "id_ed25519.pub").read_bytes(),
                connect_timeout=self.args.boot_timeout + 30,
                test_timeout=self.args.boot_timeout + self.args.report_timeout + 300,
            )
        )

    def stock_identity(self) -> dict[str, Any]:
        """Return the headset's identity from before the test, which every write is checked against."""
        if self.baseline is None:
            msg = "The stock headset has not been identified"
            raise ValueError(msg)
        return self.baseline

    def prepare_restore(self) -> None:
        """Pin the stock boot image and record the commands that flash it back by hand."""
        require(self.args.confirm_device == self.args.serial, "Flash tests require --confirm-device matching --serial")
        self.result["stock_boot"] = prepare_restore_image(
            self.args.backup, self.folder, self.args.serial, self.stock_identity(), self.folder / "test-boot.img"
        )
        base = [self.args.fastboot, "-s", self.args.fastboot_serial or self.args.serial]
        self.result["manual_restore_commands"] = [
            *([[*base, *auth]] if (auth := self.authorization(self.stock_identity()["chip_id"])) else []),
            [*base, "flash", "boot", self.result["stock_boot"]["path"]],
            [*base, "reboot"],
        ]
        self.save()

    def check_restore_image(self) -> None:
        """Refuse to flash anything once the pinned stock boot image changed."""
        saved = self.result["stock_boot"]
        require(
            backups.digest(Path(saved["path"])) == {key: saved[key] for key in ("size", "sha256")},
            "Pinned stock restoration image changed; refusing to flash",
        )

    def check_fastboot_unlock(self) -> None:
        """Refuse a locked bootloader, or one whose state is unknown."""
        try:
            output = self.fastboot("oem", "device-info")
        except ValueError:
            output = self.fastboot("getvar", "unlocked")
        require(android.unlocked(output), "Bootloader is locked or unlock state is unknown")

    def authorize_flash(self) -> None:
        """Check the restore image, the unlock and the boot partition; then send the session's authorization."""
        self.check_restore_image()
        self.check_fastboot_unlock()
        # A bootloader may list every partition but lack getvar has-slot.
        size = android.single_partition_size(self.fastboot("getvar", "all"), "boot")
        require(size is not None, "Flash tests only support a non-slotted boot partition")
        require(size == self.result["stock_boot"]["size"], "Live boot partition size differs from its original backup")
        # The bootloader's per-session authorization, where it needs one; no flashing unlock/reset.
        if auth := self.authorization(self.stock_identity()["chip_id"]):
            self.fastboot(*auth)

    def enter_fastboot(self) -> None:
        """Reboot the stock system into the bootloader and wait for an unlocked fastboot."""
        self.moved = True  # Even a command timeout may have rebooted the device.
        self.adb("reboot", "bootloader")
        serial = self.args.fastboot_serial or self.args.serial

        def detect(timeout: float) -> None:
            output = self.command([self.args.fastboot, "devices"], timeout)
            require(serial in android.device_rows(output, ("fastboot",)), "Selected fastboot serial is missing")

        self.wait("fastboot", self.args.boot_timeout, detect)
        self.check_fastboot_unlock()

    def boot(self) -> None:
        """Flash the test boot image, journalled first, and start it."""
        path = self.folder / "test-boot.img"
        require(backups.digest(path)["sha256"] == self.result["boot_sha256"], "Test image changed before boot")
        require(self.flash_mode, "Only flash-run boots the test image")
        self.authorize_flash()
        # A failed or timed-out write may still have changed storage. Journal first.
        self.boot_dirty = True
        self.result["boot_restore"] = "required"
        self.result["boot_restore_required"] = True
        self.save()
        self.fastboot("flash", "boot", str(path), timeout=self.args.boot_timeout)
        self.boot_attempted = True
        self.fastboot("reboot")

    def connect(self, timeout: float) -> None:
        """Initialize the Windows NCM link once, then authenticate stage 1 over SSH."""
        if getattr(self.args, "windows_ncm_python", None) and not self.ncm_initialized:
            serial = self.args.fastboot_serial or self.args.serial
            initialized = json.loads(self.command(windows_ncm.command(self.args.windows_ncm_python, serial), timeout))
            require(
                initialized.get("status") == "initialized" and initialized.get("serial") == serial,
                "Windows NCM initialization did not identify this headset",
            )
            self.ncm_initialized = True
            self.result["windows_ncm"] = initialized
            self.save()
            # Return through wait() so initialization and SSH each receive a
            # fresh timeout bounded by the same connection deadline.
            msg = "Windows NCM initialized; waiting for DHCP and SSH"
            raise ValueError(msg)
        self.authenticate(timeout)

    def authenticate(self, timeout: float) -> None:
        """Refuse an SSH endpoint that is not this run on this headset; cancel its connection deadline."""
        require(
            proven(self.ssh(PROOF_COMMAND, timeout), self.run_id, self.stock_identity()["chip_id"]),
            "SSH endpoint is not the expected test run and headset",
        )
        self.authenticated = True
        # Only a verified endpoint may cancel the connection deadline. The
        # independent maximum test duration still recovers a crashed runner.
        self.ssh(f"touch {contract.TEST_AUTHENTICATED}", timeout)

    def assertions(self, suffix: str = "") -> None:
        """Check the running build, the root shell, read-only storage and, after a flash, the readback.

        Stage 1 carries its build information; the installed system has no stage 1, and its boot
        image's record names the kernel.
        """
        installed = getattr(self, "installed", False)
        info = self.result["build_info"]
        if not installed:
            running = json.loads(self.ssh(f"cat {contract.BUILD_INFO}"))
            require(running == info, "Running build metadata differs from supplied image")
        require(self.ssh("uname -m") == "aarch64", "Linux is not running ARM64")
        release = self.ssh("uname -r")
        require(info.get("kernel", "").startswith(f"Linux version {release} "), "Unexpected running kernel")
        require(self.ssh("id -u") == "0", "SSH did not provide stage 1 root shell")
        require(self.ssh("printf 'SHELL-%s' $((6*7))") == "SHELL-42", "SSH shell execution failed")
        storage = self.ssh(
            'for d in /sys/class/block/*; do [ -e "$d" ] || continue; '
            'printf \'BLOCK %s %s\\n\' "${d##*/}" "$(cat "$d/ro")"; done'
        )
        (self.folder / f"storage{suffix}.txt").write_text(storage + "\n", encoding="utf-8")
        mounts = self.ssh("cat /proc/mounts")
        (self.folder / f"mounts{suffix}.txt").write_text(mounts + "\n", encoding="utf-8")
        if installed:
            # steamos-readonly disable makes the system image writable until enable or the next upgrade: then
            # the root must be super, and everything else is held to the policy as always.
            # The headset names super only when the root is that device (/proc/mounts calls it /dev/root).
            system = self.ssh(
                "[ -e /.overpressure-writable ] || exit 0; s=$(readlink -f /dev/block/by-name/super); "
                '[ "$(findmnt -fno MAJ:MIN / | tr -d "[:space:]")" = "$(cat "/sys/class/block/${s##*/}/dev")" ] '
                '&& echo "$s" || echo other'
            ).strip()
            require(system != "other", "The writable system's root is not the system image in super")
            if system:
                mounts, storage = system_counted_read_only(mounts, storage, system)
        validate_mounts(mounts, installed=installed)
        validate_storage(storage, data_device(mounts) if installed else "")
        if self.flash_mode:
            size = (self.folder / "test-boot.img").stat().st_size
            output = self.ssh(f"head -c {size} /dev/block/by-name/boot | sha256sum")
            (self.folder / f"boot-readback{suffix}.txt").write_text(output + "\n", encoding="utf-8")
            require(
                output.split() and output.split()[0] == self.result["boot_sha256"],
                "Flashed test image failed readback verification",
            )

    def http(self, endpoint: str, timeout: float = 15) -> bytes:
        """Fetch @p endpoint from stage 1's web server, bounded in time and size."""
        return evidence.http_get(f"http://{self.args.host}/{endpoint}", timeout)

    def diagnostics(self) -> None:
        """Fetch stage 1's status page, boot log and hardware report over HTTP, and its kernel log."""
        status = self.http("cgi-bin/status")
        (self.folder / "http-status.txt").write_bytes(status)
        require(self.STATUS_MARKER in status, "HTTP status page is not stage 1")
        log = self.http("cgi-bin/log?boot")
        (self.folder / "boot.log").write_bytes(log)
        require(self.run_id.encode() in log, "HTTP log does not identify this boot")
        # Wait for the init-triggered probe instead of starting a competing probe.
        self.wait(
            "hardware report",
            self.args.report_timeout,
            lambda timeout: require(
                self.ssh("test -s /run/overpressure/report.tar.gz && echo READY", timeout) == "READY",
                "Report not ready",
            ),
        )
        report = self.http("cgi-bin/report")
        (self.folder / "report.tar.gz").write_bytes(report)
        validate_report(report, self.run_id)
        (self.folder / "dmesg.txt").write_text(self.ssh("dmesg"), encoding="utf-8")

    def evidence(self, filename: str, command: str) -> None:
        """Keep a command's output as evidence; best effort, the checks decide."""
        try:
            (self.folder / filename).write_text(self.ssh(command, 60), encoding="utf-8")
        except (ValueError, OSError) as exc:
            (self.folder / filename).write_text(f"unavailable: {exc}\n", encoding="utf-8")

    def recover(self) -> None:
        """Bring the headset back to the original the stock system, restoring stock boot if the flash touched it."""
        self.result["recovery"] = "attempting"
        self.save()
        if self.boot_attempted and not self.authenticated:
            with contextlib.suppress(ValueError, OSError):
                self.authenticate(10)
        if self.authenticated:
            # Logs are best effort and must not prevent the recovery attempt.
            with contextlib.suppress(ValueError, OSError):
                (self.folder / "recovery-boot.log").write_text(
                    self.ssh("cat /run/overpressure/boot.log", timeout=10), encoding="utf-8"
                )
            try:
                target = " bootloader" if self.boot_dirty else ""
                self.ssh(f"(sleep 2; {self.REBOOT}{target}) </dev/null >/dev/null 2>&1 &", timeout=10)
            except (ValueError, OSError):
                pass  # A dropped SSH connection can mean the reboot already began.
        if self.boot_dirty:
            self.restore_boot()
        rebooted_fastboot = False

        def stock(timeout: float) -> dict[str, Any]:
            nonlocal rebooted_fastboot
            try:
                identity = self.identity(timeout)
                require(identity == self.baseline, "Returned Android identity does not match original headset/build")
            except (ValueError, OSError):
                if not rebooted_fastboot:
                    serial = self.args.fastboot_serial or self.args.serial
                    output = self.command([self.args.fastboot, "devices"], timeout)
                    if serial in android.device_rows(output, ("fastboot",)):
                        self.fastboot("reboot", timeout=timeout)
                        rebooted_fastboot = True
                msg = f"Waiting for the original {self.STOCK} to complete boot"
                raise ValueError(msg) from None
            return identity

        self.wait(f"stock {self.STOCK} recovery", self.args.recovery_timeout, stock)
        self.result["recovery"] = "verified"
        if self.result["boot_restore"] == "flash_acknowledged":
            self.result["boot_restore"] = "android_boot_verified"

    def restore_boot(self) -> None:
        """Flash the pinned stock boot image back once the headset is in fastboot."""
        self.result["boot_restore"] = "attempting"
        self.save()
        serial = self.args.fastboot_serial or self.args.serial

        def ready(timeout: float) -> None:
            output = self.command([self.args.fastboot, "devices"], timeout)
            if serial in android.device_rows(output, ("fastboot",)):
                return
            # A partial/failed write could still have left a bootable stock image.
            identity = self.identity(timeout)
            require(identity == self.baseline, "Unexpected Android identity during restoration")
            self.adb("reboot", "bootloader", timeout=timeout)
            msg = "Waiting for bootloader to restore original boot image"
            raise ValueError(msg)

        self.wait("fastboot for stock boot restoration", self.args.recovery_timeout, ready)
        self.authorize_flash()
        self.fastboot("flash", "boot", self.result["stock_boot"]["path"], timeout=self.args.boot_timeout)
        self.boot_dirty = False
        self.result["boot_restore"] = "flash_acknowledged"
        self.result["boot_restore_required"] = False
        self.save()
        self.fastboot("reboot")

    def execute(self) -> int:
        """Run every step; whatever happens, bring the headset back and record the result. 0 when all passed."""
        failed = False
        try:
            if self.args.command != "preflight":
                self.step("prepare test boot image", self.prepare)
            self.baseline = self.step("identify stock headset", self.identity)
            self.result["identity"] = self.baseline
            if self.flash_mode:
                self.step("verify and pin stock boot restoration image", self.prepare_restore)
            rootfs = self.args.rootfs if self.args.command == "preflight" else self.folder / "rootfs.tar"
            self.step("userspace preflight", lambda: self.preflight(rootfs))
            if self.args.command != "preflight":
                self.step("enter unlocked fastboot", self.enter_fastboot)
                self.step("flash test boot image", self.boot)
                self.step("SSH identity", lambda: self.wait("SSH", self.args.boot_timeout, self.connect))
                self.step("Linux shell and read-only storage", self.assertions)
                self.step("HTTP and diagnostic report", self.diagnostics)
        except (Exception, KeyboardInterrupt) as exc:  # noqa: BLE001  # whatever stops the run is its result
            failed = True
            self.result["error"] = str(exc) or "Interrupted"
        finally:
            if self.moved:
                try:
                    self.step(f"return to the original {self.STOCK}", self.recover)
                except (Exception, KeyboardInterrupt) as exc:  # noqa: BLE001  # recorded; the run still ends cleanly
                    failed = True
                    self.result["recovery"] = "failed"
                    self.result["recovery_error"] = str(exc) or "Interrupted"
            self.result["boot_restore_required"] = self.boot_dirty
            self.result.update(status="failed" if failed else "passed", finished=utc())
            self.save()
            # A per-run credential must not remain usable after the test.
            (self.folder / "id_ed25519").unlink(missing_ok=True)
        print(f"{self.result['status'].upper()}: {self.folder / 'result.json'}", flush=True)
        return 1 if failed else 0


def main(  # noqa: C901  # every option checked before the headset is touched
    runner: type[AcceptanceRunner],
    argv: list[str] | None = None,
    *,
    default_tools: Callable[[argparse.Namespace], None],
    rootfs: Callable[[], Path],
) -> int:  # every option checked before the headset is touched
    """Run the acceptance runner's command line with @p runner: preflight or flash-run."""
    ap = argparse.ArgumentParser(prog="overpressure hwtest", description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)
    for name in ("preflight", "flash-run"):
        p = sub.add_parser(name)
        p.add_argument(
            "--serial", required=name != "preflight", help="authorized ADB serial (preflight can select a sole device)"
        )
        p.add_argument("--adb", help="adb to run (default: the settings' tool)")
        p.add_argument(
            "--out",
            type=Path,
            default=REPO / "out" / ("hardware-" + uuid.uuid4().hex[:12]),
            help="new result directory (never overwritten)",
        )
        if name == "preflight":
            p.add_argument(
                "--rootfs",
                type=Path,
                help="the stage-1 root file system tar (default: the newest one the image build wrote)",
            )
        else:
            p.add_argument("--image", type=Path, required=True)
            p.add_argument("--fastboot", help="fastboot to run (default: the settings' tool)")
            p.add_argument("--fastboot-serial", help="explicit fastboot serial if different from ADB")
            p.add_argument("--ssh", default="ssh")
            p.add_argument("--ssh-keygen", default="ssh-keygen")
            p.add_argument(
                "--windows-ncm-python",
                help="Python with pyusb and libusb-package (pyproject.toml); enable UsbDk NCM initialization",
            )
            p.add_argument("--host", default="172.16.42.1", help="headset USB IPv4 address")
            for flag, default in (("boot", 180), ("report", 180), ("recovery", 420)):
                p.add_argument(f"--{flag}-timeout", type=int, default=default)
            p.add_argument("--backup", type=Path, required=True, help="verified original device backup")
            p.add_argument("--confirm-device", required=True, help="repeat --serial to authorize boot writes")
    args = ap.parse_args(argv)
    default_tools(args)
    if args.command == "preflight" and args.rootfs is None:
        args.rootfs = rootfs()
    try:
        for tool in ("adb", "fastboot", "ssh", "ssh_keygen"):
            if hasattr(args, tool):
                require(shutil.which(str(getattr(args, tool))), f"Required executable missing: {getattr(args, tool)}")
        if args.command != "preflight":
            ipaddress.IPv4Address(args.host)
            if args.windows_ncm_python:
                require(sys.platform == "win32", "--windows-ncm-python requires Windows")
                found = shutil.which(str(args.windows_ncm_python))
                require(found, "Windows NCM Python executable is missing")
                # CreateProcess rejects relative paths written with forward slashes.
                args.windows_ncm_python = str(Path(str(found)).resolve())
            require(
                all(getattr(args, f"{n}_timeout") > 0 for n in ("boot", "report", "recovery")),
                "Timeouts must be positive",
            )
            require(args.confirm_device == args.serial, "--confirm-device must match --serial")
        elif args.serial is None:
            args.serial = android.select_device(args.adb, None)
        return runner(args).execute()
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

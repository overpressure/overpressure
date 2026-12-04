# SPDX-License-Identifier: Unlicense
"""The engine as a server for the app: overpressure serve --json [--demo | --demo-fresh].

One long-lived process, JSON lines both ways. The app sends requests, ``{"id": N, "request": NAME, ...}``;
each gets one answer, ``{"id": N, "result": {...}}`` or ``{"id": N, "error": TEXT}``. An answer that takes
time (the network, the checks) comes later, from a thread; the other requests are answered meanwhile.

Events flow freely. A run's are install --json's events (docs/reference/engine-protocol.md, "Events"), each with
``"run"`` set to the run's id, then ``{"event": "exited", "run": ID, "code": N}``. A job (a download, a
backup's export or import, the logs, a step of Advanced mode) sends ``job-line``, ``job-progress`` and
last ``job-ended``, each with ``"job"`` set to its id.

One thing at a time: a run, a download, a backup's export or import, the logs or a step; the checks, the
releases and the plan only look, and may come any time.

The protocol is versioned (PROTOCOL, in hello's answer): an app refuses a newer major. Its requests are
listed in docs/reference/engine-protocol.md, "The app's server". --demo runs nothing: fake engines, steps,
checks, downloads
and backups (the window's demo fakes), as if an earlier install had done all but its last stage;
--demo-fresh starts with nothing done. The demo treats a development checkout as a downloaded release.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import queue
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, ClassVar

from . import (
    BUNDLED,
    CODE,
    appupdate,
    backup,
    carryover,
    catalogue,
    disclaimer,
    doctor,
    keep,
    localconfig,
    progress,
    ssh,
    version,
)
from . import headset as headsets
from .engines import BackupJob, ChildEngine, DemoBackupJob, DemoEngine
from .headset import INSTALL, Found, Headset, Registry, discover
from .steps import DemoProcess, StepProcess, Steps, browse, demo_checks

#: The protocol's major and minor version: a new request or field raises the minor, a change the major.
PROTOCOL = (1, 1)
#: What the app remembers (the version whose disclaimer was seen, the app update the owner skipped), beside the
#: window's (out/window.json).
STATE = "out/app.json"
APPEARANCES = ("system", "light", "dark")
#: The owner's settings the app's Settings page shows (localconfig.OWNER_FILE), with their defaults.
DEFAULTS: dict[str, Any] = {
    "appearance": "system",
    "disclaimer_every_start": True,
    "ssh_public_key": "",
    "ssh_private_key": "",
    "wifi_ssid": "",
}
#: The Wi-Fi password the owner keeps for later, in the owner's settings file, protected (overpressure/keep.py).
WIFI_PASSWORD = "wifi_password"  # noqa: S105  # the setting's name, not a password
#: How long a look at the headset counts for its questions (seconds): the app looks every few seconds.
LOOK_FRESH = 60
#: How long the server waits, once the app has gone, for a job to end (a step that writes, an import): its bound.
JOB_END_SECONDS = 3 * 3600
#: How long a plan (the engine's --plan, which runs nothing) may take before its engine is ended.
PLAN_SECONDS = 120
#: Where a public key the owner pasted and kept goes (the owner's ssh_public_key then names it).
PASTED_KEY = Path("out") / "owner-key.pub"
#: A public key's first word, by its kind (an OpenSSH .pub file).
KEY_KINDS = ("ssh-", "ecdsa-", "sk-")
KEY_MOST = 16384  # a public key file is small; a larger one is something else
#: How a run's engine is made: (codename, name, workflow) -> an engine (ChildEngine, DemoEngine, a test's fake).
Engines = Callable[[str, str, str], ChildEngine | DemoEngine]
#: The demo's branches of a headset's repository, main first.
DEMO_BRANCHES = ("main", "feat/assess", "fix/edl-drain")
#: What the demo offers as published releases, newest first: (version, prerelease).
DEMO_RELEASES = (("2026.11.0b1", True), ("2026.11.0b0", True), ("1.0-beta.5", True), ("1.0-beta.4", True))
#: What the demo offers as the app's update (OVERPRESSURE_DEMO_APP_UPDATE=1): no manifest, nothing downloads.
DEMO_APP_UPDATE = appupdate.Update(
    "2026.12.0",
    "2026.12.0",
    "",
    "https://github.com/overpressure/overpressure/releases",
    "The demo's update: nothing downloads. Its notes read as a release's do.\n\n"
    "The app:\n- The update's dialog opens at start; *Skip this version* keeps it closed.\n"
    "- Settings' About shows the version and looks for a newer one.\n\n"
    "For plugin makers:\n- Plugin API 2.3: `Headset.update_build()` names what an update is made of.\n\n"
    "Known issues: https://github.com/overpressure/overpressure/issues",
)
#: How long the demo's headset takes to show up after the app's first look, in seconds (times the pace).
DEMO_PLUG_IN = 2.5
#: What the demo's look finds, by OVERPRESSURE_DEMO_STATE (maker by default): a headset as it may be plugged in.
DEMO_FOUND = {
    headsets.MAKER: Found(
        headsets.MAKER,
        "PICO OS",
        "5.13.8",
        (("Developer mode", "On"), ("Bootloader", "Locked"), ("Battery", "84 %")),
        ("install",),
    ),
    headsets.OVERPRESSURE: Found(
        headsets.OVERPRESSURE,
        "overpressure",
        "2026.11.0b0",
        (("Installed by", "This computer"), ("Battery", "71 %")),
        ("upgrade", "check", "restore"),
    ),
    headsets.BOOTLOADER: Found(
        headsets.BOOTLOADER, "Bootloader", "", (("Bootloader", "Unlocked"),), ("install", "restore")
    ),
    headsets.EDL: Found(headsets.EDL, "Emergency download mode", "", (), ("restore",)),
    headsets.UNKNOWN: Found(
        headsets.UNKNOWN, note="Put the headset on and accept the USB debugging prompt, then look again."
    ),
}
#: The workflow the demo's backups stand for: a restore (the demo answers it from them, not from this computer).
DEMO_RESTORE = "restore"
#: The demo's earlier overpressure folder, offered with OVERPRESSURE_DEMO_CARRY_OVER=1.
DEMO_EARLIER = "overpressure-2026.11.0b0"
#: What a job is, in the words of the refusal while it runs.
JOB_WORDS = {
    "download": "A download",
    "export": "The backup's export",
    "import": "The backup's import",
    "use": "The check of the backup",
    "logs": "Saving the logs",
    "carry": "Bringing the earlier overpressure's data over",
    "step": "A step of Advanced mode",
}
#: A job's item: ("line", text) or ("exit", code).
Item = tuple[str, str | int]


class RefusedError(Exception):
    """A request that cannot be answered; its message is the answer's error."""


@dataclass
class Later:
    """An answer that takes time: WORK runs on a thread, and its result (or RefusedError) is the answer."""

    work: Callable[[], dict[str, Any]]


def child_engines(codename: str, _name: str, workflow: str) -> ChildEngine:
    """Return the real engine: install --json as a child."""
    return ChildEngine(codename, workflow)


def demo_engines(pace: float = 1.0, *, recorded: bool = True) -> Engines:
    """Return the demo's engines at PACE (0 in tests), one per headset and workflow, so a retry goes on.

    RECORDED: the install starts as if an earlier run had done every stage but the last.
    """
    made: dict[tuple[str, str], DemoEngine] = {}

    def make(codename: str, name: str, workflow: str) -> DemoEngine:
        key = (codename, workflow)
        if key not in made:
            made[key] = DemoEngine(pace=pace, codename=codename, name=name, workflow=workflow, recorded=recorded)
        return made[key]

    return make


class Download:
    """A headset's release downloaded into devices/ (catalogue.add) on a thread: its lines, then its exit."""

    def __init__(self, codename: str, channel: str, wanted: str, root: Path, branch: str = "") -> None:
        """Download CODENAME's release WANTED, else the newest on CHANNEL, or BRANCH, into ROOT/devices."""
        self.items: queue.Queue[Item] = queue.Queue()
        self.codename, self.channel, self.wanted, self.root, self.branch = codename, channel, wanted, root, branch

    def start(self) -> None:
        """Start it."""
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        def log(line: str) -> None:
            self.items.put(("line", line))

        try:
            catalogue.add(
                self.codename, channel=self.channel, version=self.wanted, branch=self.branch, root=self.root, log=log
            )
        except Exception as exc:  # noqa: BLE001  # any end must reach the job (a bad zip too), or the server stays busy
            log(f"error: {exc or type(exc).__name__}")
            self.items.put(("exit", 1))
            return
        self.items.put(("exit", 0))


#: How a carry job names what came over, one line each.
BROUGHT = "brought: "


def key_problem(path: Path) -> str:
    """Return why PATH is no public SSH key (an OpenSSH .pub file), or ""."""
    try:
        if not path.is_file() or path.stat().st_size > KEY_MOST:
            return f"{path} is no public key file"
        first = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return f"{path} cannot be read"
    if not first.startswith(KEY_KINDS):
        return f"{path} is no public key (a .pub file starts with ssh-ed25519, ssh-rsa or ecdsa-...)"
    return ""


def _amount(done: int, total: int) -> str:
    """Return bytes done of all in words: "1.2 of 6.8 GB"."""
    unit, size = next(((u, s) for u, s in (("GB", 1e9), ("MB", 1e6)) if total >= s), ("kB", 1e3))
    return f"{done / size:.1f} of {total / size:.1f} {unit}"


class CarryJob:
    """An earlier overpressure's data brought into the root (carryover.carry) on a thread.

    Its lines: how far it is by bytes, then what came (BROUGHT), then its exit.
    """

    def __init__(self, old: Path, root: Path) -> None:
        """Bring OLD's data into ROOT."""
        self.items: queue.Queue[Item] = queue.Queue()
        self.old, self.root = old, root

    def start(self) -> None:
        """Start it."""
        threading.Thread(target=self._run, daemon=True).start()

    def _report(self, done: int, total: int, what: str) -> None:
        fraction = done / total if total else None
        self.items.put(("line", progress.line(f"{what}… {_amount(done, total)}" if total else f"{what}…", fraction)))

    def _run(self) -> None:
        try:
            brought = carryover.carry(
                self.old,
                self.root,
                headset_files=carryover.headset_files,
                say=lambda _line: None,
                report=self._report,
            )
        except Exception as exc:  # noqa: BLE001  # any end must reach the job, or the server stays busy
            self.items.put(("line", f"error: {exc or type(exc).__name__}"))
            self.items.put(("exit", 1))
            return
        for words in brought:
            self.items.put(("line", BROUGHT + words))
        self.items.put(("exit", 0))


class DemoCarry:
    """--demo's carry: the backup copied as if to another disk; nothing is read or written."""

    def __init__(self, *, pace: float = 1.0) -> None:
        """Pretend to bring an earlier folder's data over; PACE scales the pauses (0 in tests)."""
        self.items: queue.Queue[Item] = queue.Queue()
        self.pace = pace

    def start(self) -> None:
        """Send the demo's lines on a thread."""

        def work() -> None:
            total = 6_800_000_000
            self.items.put(("line", progress.line(f"Copying the settings (.env)… {_amount(0, total)}", 0)))
            for n in range(1, 21):
                time.sleep(0.12 * self.pace)
                done = total * n // 20
                self.items.put(("line", progress.line(f"Moving the backup… {_amount(done, total)}", done / total)))
            for words in ("the settings (.env)", "the backup (backup/, moved)"):
                self.items.put(("line", BROUGHT + words))
            self.items.put(("exit", 0))

        threading.Thread(target=work, daemon=True).start()


class DemoDownload:
    """--demo's download: a few progress lines; nothing is fetched or written."""

    def __init__(self, name: str, wanted: str, *, pace: float = 1.0) -> None:
        """Pretend to download NAME's release WANTED; PACE scales the pauses (0 in tests)."""
        self.items: queue.Queue[Item] = queue.Queue()
        self.name, self.wanted, self.pace = name, wanted, pace

    def start(self) -> None:
        """Send the demo's lines on a thread."""

        def work() -> None:
            self.items.put(("line", f"downloading {self.name} {self.wanted} (the demo fetches nothing)"))
            for n in range(1, 11):
                time.sleep(0.15 * self.pace)
                self.items.put(("line", progress.line(f"{n * 4} of 40 MB", n / 10)))
            self.items.put(("line", "checked against its SHA-256"))
            self.items.put(("exit", 0))

        threading.Thread(target=work, daemon=True).start()


@dataclass
class Job:
    """Something running besides a run: its id, what it is, and what reads its lines."""

    id: str
    kind: str
    codename: str
    source: Any  # Download, DemoDownload, BackupJob, StepProcess, DemoProcess: items, and for a step stop()
    done: Callable[[int], None] | None = None  # what follows its end (a download: the headsets found anew)
    writes: bool = False  # a step that writes to the headset: never stopped, it ends by itself


class Server:
    """Answers the app's requests and passes runs' and jobs' events on, one JSON object per line on OUT."""

    def __init__(  # noqa: PLR0913  # what it serves, where it writes, and where it keeps what
        self,
        registry: Registry,
        out: IO[str],
        *,
        demo: bool = False,
        engines: Engines | None = None,
        root: Path | None = None,
        environ: dict[str, str] | None = None,
        pace: float = 1.0,
        rediscover: Callable[[], Registry] = discover,
    ) -> None:
        """Serve REGISTRY's headsets on OUT; DEMO runs nothing; ROOT holds the settings and devices/ (tests).

        PACE scales the demo's pauses (0 in tests); REDISCOVER finds the headsets again after a download.
        """
        self.registry = registry
        self.out = out
        self.demo = demo
        self.pace = pace
        self.engines = engines or (demo_engines(pace) if demo else child_engines)
        self.root = root or localconfig.ROOT
        self.environ = os.environ if environ is None else environ
        self.rediscover = rediscover
        self.lock = threading.Lock()
        self.ids = itertools.count(1)
        self.run: str | None = None  # the run under way: its id
        self.engine: ChildEngine | DemoEngine | None = None
        self.job: Job | None = None  # the job under way
        self.after: list[Callable[[], None]] = []  # what a request does once its answer is out (a run's start)
        self.values: dict[tuple[str, str], dict[str, str]] = {}  # (codename, step) -> its parameters' values
        self.demo_downloaded: dict[str, dict[str, Any]] = {}  # the demo's downloads: codename -> its record
        self.demo_plugged: dict[str, float] = {}  # the demo's looks: codename -> when its headset shows up
        self.looks: dict[str, tuple[float, Found]] = {}  # codename -> the latest look and when (Headset.questions)
        now = round(time.time())
        self.demo_backups: list[dict[str, Any]] = [  # the demo's backups, the way back first
            {"name": "stock-demo", "size": 9 * 2**30, "made": now - 86400 * 12, "ours": True, "active": True},
            {"name": "stock-20261016", "size": 12 * 2**30, "made": now - 86400 * 43, "ours": True, "active": False},
        ]

    # -- the wire ---------------------------------------------------------------------------
    def write(self, message: dict[str, Any]) -> None:
        """Write one message as a line; the lock keeps events and answers from interleaving."""
        line = json.dumps(message, ensure_ascii=False)
        with self.lock, contextlib.suppress(OSError, ValueError):  # the app has gone: nothing to tell
            self.out.write(line + "\n")
            self.out.flush()

    def serve(self, inp: IO[str]) -> int:
        """Answer requests from INP until it ends; a run under way is asked to stop then, and a job is waited for.

        A run's engine finishes a write before it stops. A job is stopped when it may be (a step that writes to the
        headset may not), then waited for: its lines are read to its end, so that its program never meets a closed
        pipe midway, and a download or an import, threads of this process, end with their files whole.
        """
        for line in inp:
            if line.strip():
                self.respond(line)
        if self.engine is not None:
            self.engine.stop()
        job = self.job
        if job is not None:
            if not job.writes and hasattr(job.source, "stop"):
                job.source.stop()
            end = time.monotonic() + JOB_END_SECONDS
            while self.job is job and time.monotonic() < end:
                time.sleep(0.2)
        return 0

    def respond(self, line: str) -> None:
        """Answer one request line, then do what has to follow its answer: a run's events come after its id."""
        answer = self.handle(line)
        if answer is not None:
            self.write(answer)
        after, self.after = self.after, []
        for action in after:
            action()

    def handle(self, line: str) -> dict[str, Any] | None:
        """Return the answer to one request line; None when it comes later, from a thread."""
        try:
            message = json.loads(line)
        except ValueError:
            return {"id": None, "error": "not JSON"}
        if not isinstance(message, dict):
            return {"id": None, "error": "not a JSON object"}
        ident = message.get("id")
        handler = self.REQUESTS.get(str(message.get("request")))
        if handler is None:
            return {"id": ident, "error": f"unknown request: {message.get('request')}"}
        return self._run_handler(ident, handler, message)

    def _run_handler(
        self, ident: object, handler: Callable[[Server, dict[str, Any]], Any], message: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Return HANDLER's answer to MESSAGE, its refusal or its fault; None when it comes later, from a thread."""
        try:
            result = handler(self, message)
        except RefusedError as exc:
            self.after.clear()  # a refused request starts nothing
            return {"id": ident, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001  # one request's fault is its answer: the server goes on
            self.after.clear()
            return {"id": ident, "error": f"{type(exc).__name__}: {exc}"}
        if isinstance(result, Later):
            threading.Thread(target=self._later, args=(ident, result), daemon=True).start()
            return None
        return {"id": ident, "result": result}

    def _later(self, ident: object, later: Later) -> None:
        try:
            self.write({"id": ident, "result": later.work()})
        except RefusedError as exc:
            self.write({"id": ident, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001  # the app is told instead of waiting for ever
            self.write({"id": ident, "error": f"{type(exc).__name__}: {exc}"})

    # -- what a request names, and what runs --------------------------------------------------
    def headset(self, message: dict[str, Any]) -> Headset:
        """Return the headset the request names (codename), or refuse."""
        codename = str(message.get("codename", ""))
        headset = self.registry.headsets.get(codename)
        if headset is None:
            msg = f"no headset {codename!r} on this computer"
            raise RefusedError(msg)
        return headset

    def busy(self) -> str:
        """Return what runs now, in words, or "" when nothing does: one thing at a time."""
        if self.run is not None:
            return "The installer is running. Let it finish, or stop it, first."
        if self.job is not None:
            return f"{JOB_WORDS[self.job.kind]} is running. Let it finish first."
        return ""

    def refuse_if_busy(self) -> None:
        """Refuse when something runs."""
        problem = self.busy()
        if problem:
            raise RefusedError(problem)

    # -- settings and the disclaimer --------------------------------------------------------
    def settings(self) -> dict[str, Any]:
        """Return the app's settings, the defaults for what the files lack, and the folder they are kept in.

        An app before the owner's settings file kept its appearance in its own file: that still counts.
        """
        try:
            data = json.loads((self.root / STATE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        kept = data if isinstance(data, dict) else {}
        owner = localconfig.owner_settings(self.root)
        found = {key: owner.get(key, kept.get(key, value)) for key, value in DEFAULTS.items()}
        return {
            **found,
            "wifi_saved": bool(owner.get(WIFI_PASSWORD)),
            "disclaimer_seen": str(kept.get("disclaimer_seen", "")),
            "update_skipped": str(kept.get("update_skipped", "")),
            "folder": str(self.root),
        }

    def save(self, settings: dict[str, Any]) -> None:
        """Keep the owner's settings in their file, and what the app remembers in its own."""
        localconfig.save_owner_settings({key: settings[key] for key in DEFAULTS}, self.root)
        path = self.root / STATE
        path.parent.mkdir(parents=True, exist_ok=True)
        state = {key: settings[key] for key in ("disclaimer_seen", "update_skipped")}
        with path.open("w", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(state, indent=1) + "\n")

    def disclaimer_due(self) -> bool:
        """Tell whether the app shows the disclaimer on this start: on every start, else once per version."""
        settings = self.settings()
        return bool(settings["disclaimer_every_start"]) or settings["disclaimer_seen"] != version.current()

    def _hello(self, _message: dict[str, Any]) -> dict[str, Any]:
        return {
            "protocol": "{}.{}".format(*PROTOCOL),
            "version": version.describe(),
            "platform": sys.platform,
            "demo": self.demo,
            "first_setup": self.first_setup(),
            "disclaimer": {
                "title": disclaimer.TITLE,
                "text": disclaimer.TEXT,
                "accept": disclaimer.ACCEPT,
                "due": self.disclaimer_due(),
                "accepted": disclaimer.accepted(self.environ),
            },
        }

    def _settings(self, _message: dict[str, Any]) -> dict[str, Any]:
        return self.settings()

    def _set_settings(self, message: dict[str, Any]) -> dict[str, Any]:
        settings = self.settings()
        appearance = message.get("appearance", settings["appearance"])
        if appearance not in APPEARANCES:
            msg = f"appearance is one of {', '.join(APPEARANCES)}"
            raise RefusedError(msg)
        settings["appearance"] = appearance
        if "disclaimer_every_start" in message:
            settings["disclaimer_every_start"] = message["disclaimer_every_start"] is True
        if "ssh_public_key" in message:
            key = str(message["ssh_public_key"] or "").strip()
            problem = key_problem(Path(key)) if key else ""
            if problem:
                raise RefusedError(problem)
            settings["ssh_public_key"] = key
        if "ssh_private_key" in message:  # its location only: the file is never read or copied
            key = str(message["ssh_private_key"] or "").strip()
            problem = ssh.private_key_problem(Path(key)) if key else ""
            if problem:
                raise RefusedError(problem)
            settings["ssh_private_key"] = key
        if "ssh_public_key_line" in message:
            settings["ssh_public_key"] = self.keep_key_line(str(message["ssh_public_key_line"] or ""))
        # Words as they are ("" for none): the Wi-Fi's name, the app update whose dialog no longer opens by itself.
        settings.update(
            {key: str(message[key] or "").strip() for key in ("wifi_ssid", "update_skipped") if key in message}
        )
        if "wifi_password" in message:
            self.keep_wifi_password(str(message["wifi_password"] or ""))
            settings["wifi_saved"] = bool(message["wifi_password"])
        self.save(settings)
        return settings

    def keep_key_line(self, line: str) -> str:
        """Keep a public key the owner pasted in PASTED_KEY; return its path for ssh_public_key ("" for none)."""
        line = line.strip()
        if not line:
            return ""
        if not ssh.is_public_key(line.encode()) or len(line.split()) < 2:  # noqa: PLR2004  # its kind and the key
            raise RefusedError(ssh.NO_PUBLIC_KEY)
        path = self.root / PASTED_KEY
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(line.encode() + b"\n")
        return str(path)

    def keep_wifi_password(self, password: str) -> None:
        """Keep the Wi-Fi password protected in the owner's settings file ("" forgets it)."""
        localconfig.save_owner_settings({WIFI_PASSWORD: keep.seal(password)}, self.root)
        keep.protect_file(self.root / localconfig.OWNER_FILE)

    def saved(self, setting: str) -> str:
        """Return what the owner kept for a question's field SETTING: the Wi-Fi, the public key's line; else ""."""
        owner = localconfig.owner_settings(self.root)
        if setting == "wifi_password":
            try:
                return keep.unseal(str(owner.get(WIFI_PASSWORD) or ""))
            except ValueError:
                return ""
        if setting == "ssh_public_key":
            path = Path(str(owner.get("ssh_public_key") or ""))
            with contextlib.suppress(OSError):
                if path.is_file():
                    return path.read_text(encoding="utf-8").strip().splitlines()[0]
            return ""
        return str(owner.get(setting) or "") if setting in DEFAULTS else ""

    def looked(self, headset: Headset) -> Found | None:
        """Return the latest look at HEADSET while it is recent (LOOK_FRESH), else None: nothing is known."""
        latest = self.looks.get(headset.info.codename)
        if latest is None or time.monotonic() - latest[0] > LOOK_FRESH:
            return None
        return latest[1]

    def questions(self, headset: Headset, workflow: str) -> list[dict[str, Any]]:
        """Return WORKFLOW's questions as the app shows them before the start: each field with what is kept for it.

        What the latest look shows done already is left out (Headset.questions with it). A field's value is what
        the owner kept (the network's name, the key's line); a secret is never sent: its field says it is kept
        ("saved"), and the start fills it in.
        """
        found = []
        for ask in headset.questions(workflow, self.looked(headset)):
            event = ask.event()
            subs = [s for item in event["fields"] for o in item["options"] for s in o["fields"]]
            for item in [*event["fields"], *subs]:
                kept = self.saved(item["setting"]) if item["setting"] else ""
                item["value"] = "" if item["secret"] else kept
                item["saved"] = bool(kept) if item["secret"] else False
            found.append(event)
        return found

    def early_answers(self, headset: Headset, workflow: str, given: object) -> dict[str, dict]:
        """Return the owner's answers to WORKFLOW's questions for the engine: a field left as kept (null) filled in.

        An action without an answer was not shown (the look found it done: the headset plugged in), as the app
        starts only once each it shows is answered: it is answered here, so the engine does not ask it either. The
        look is not asked again: it may have gone stale on the way to the start. A consent or a form never is.
        A question only the latest look brought (the restore's way into a headset another computer installed)
        is taken too when the app answered it, however old that look is now: the app showed it from that look.
        """
        given = given if isinstance(given, dict) else {}
        early: dict[str, dict] = {}
        asks = list(headset.questions(workflow))
        latest = self.looks.get(headset.info.codename)
        if latest is not None:
            seen = {ask.id for ask in asks}
            asks += [
                a
                for a in headset.questions(workflow, latest[1])
                if a.id not in seen and isinstance(given.get(a.id), dict)
            ]
        for ask in asks:
            answer = given.get(ask.id)
            if not isinstance(answer, dict):
                if ask.kind == "action":
                    early[ask.id] = {"answer": ask.id, "accepted": True, "values": {}}
                continue
            raw = answer.get("values") if isinstance(answer.get("values"), dict) else {}
            values = {}
            for item in ask.every_field():
                value = raw.get(item.name)
                values[item.name] = self.saved(item.setting) if value is None and item.setting else str(value or "")
            early[ask.id] = {"answer": ask.id, "accepted": answer.get("accepted") is True, "values": values}
        return early

    def _open_folder(self, _message: dict[str, Any]) -> dict[str, Any]:
        """Show the folder overpressure keeps its data in, in the system's file manager (the demo: nothing)."""
        if not self.demo:
            if sys.platform == "win32":
                os.startfile(self.root)  # noqa: S606  # Windows only: our own folder
            else:
                opener = "open" if sys.platform == "darwin" else "xdg-open"
                subprocess.Popen(  # noqa: S603  # a fixed program on our own folder
                    [opener, str(self.root)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
        return {}

    def _accept_disclaimer(self, message: dict[str, Any]) -> dict[str, Any]:
        settings = self.settings()
        settings["disclaimer_every_start"] = bool(message.get("every_start", settings["disclaimer_every_start"]))
        settings["disclaimer_seen"] = version.current()
        self.save(settings)
        disclaimer.accept(self.environ)  # the engines it starts inherit it, as with --accept-disclaimer
        return settings

    # -- headsets: the catalogue, what is here, releases, downloads, updates -----------------
    def record(self, codename: str) -> dict[str, Any]:
        """Return what the download of CODENAME recorded (the demo's own downloads first)."""
        return self.demo_downloaded.get(codename) or catalogue.record_of(codename, self.root)

    def downloaded(self, codename: str) -> str:
        """Return what is downloaded of CODENAME in words, or ""; in the demo its downloads, a checkout a release."""
        demo = self.demo_downloaded.get(codename)
        if demo is not None:
            if not catalogue.is_preview(demo):
                return f"release {demo['tag']}"
            branch = catalogue.preview_branch(demo)
            return "preview (main)" if branch == catalogue.MAIN else f"branch {branch}"
        found = catalogue.installed(codename, self.root)
        if self.demo and found == catalogue.CHECKOUT:
            return f"release {DEMO_RELEASES[1][0]}"
        return found

    def checkout(self, codename: str) -> bool:
        """Tell whether devices/CODENAME is a development checkout; the demo treats one as a download."""
        return not self.demo and (self.root / "devices" / codename / ".git").exists()

    def _headsets(self, _message: dict[str, Any]) -> dict[str, Any]:
        known = {**catalogue.CATALOGUE, **catalogue.IN_DEVELOPMENT}
        codenames = list(known) + [c for c in self.registry.headsets if c not in known]
        found = []
        for codename in codenames:
            entry = known.get(codename)
            headset = self.registry.headsets.get(codename)
            info = headset.info if headset is not None else None
            record = self.record(codename)
            found.append(
                {
                    "codename": codename,
                    "name": info.name if info else entry.name if entry else codename,
                    "soc": (info.soc if info else "") or (entry.soc if entry else ""),
                    "year": entry.year if entry else 0,
                    "repository": entry.repository if entry else "",
                    "development": codename in catalogue.IN_DEVELOPMENT,
                    "downloaded": self.downloaded(codename),
                    "checkout": self.checkout(codename),
                    "channel": str(record.get("channel") or ""),
                    "branch": catalogue.preview_branch(record) if catalogue.is_preview(record) else "",
                    # The downloaded support's commit, short (its headset.json): a branch's moves with each download.
                    "commit": str(headsets.manifest(self.root / "devices" / codename).get("commit") or "")[:7],
                    "pinned": bool(record.get("pinned")),
                    "refused": self.registry.refused.get(codename, ""),
                    "workflows": self.workflows(headset) if headset is not None else [],
                    "has_steps": bool(headset is not None and list(headset.steps())),
                    "assesses": headset is not None and self.assesses(headset),
                }
            )
        return {"headsets": found}

    def workflows(self, headset: Headset) -> list[dict[str, Any]]:
        """Return HEADSET's workflows for the app, each with why it cannot run now ("" when it can)."""
        return [
            {
                "key": w.key,
                "title": w.title,
                "summary": w.summary,
                "erases": w.erases,
                "changes": w.changes,
                "problem": self.workflow_problem(headset, w.key),
            }
            for w in headset.workflows()
        ]

    def workflow_problem(self, headset: Headset, workflow: str) -> str:
        """Return why HEADSET's WORKFLOW cannot run now ("" when it can).

        The demo's restore asks its own backups, not this computer's: what it offers and its Backups list agree.
        """
        if self.demo and workflow == DEMO_RESTORE:
            return "" if self.demo_backups else f"This computer has no backup of your headset: {backup.HOW_TO_IMPORT}."
        return headset.workflow_problem(workflow)

    def assesses(self, headset: Headset) -> bool:
        """Tell whether HEADSET looks at itself on USB (Headset.assess); the demo's every headset with workflows."""
        if self.demo:
            return bool(list(headset.workflows()))
        return type(headset).assess is not Headset.assess

    def _assess(self, message: dict[str, Any]) -> Later:
        headset = self.headset(message)
        self.refuse_if_busy()  # a run or a step has the headset's USB
        codename = headset.info.codename
        if self.demo and (message.get("first") or codename not in self.demo_plugged):
            self.demo_plugged[codename] = time.monotonic() + DEMO_PLUG_IN * self.pace

        def work() -> dict[str, Any]:
            if self.demo:
                ready = time.monotonic() >= self.demo_plugged[codename]
                wanted = self.environ.get("OVERPRESSURE_DEMO_STATE", headsets.MAKER)
                found = DEMO_FOUND.get(wanted, DEMO_FOUND[headsets.MAKER]) if ready else Found(headsets.ABSENT)
            else:
                looked = headset.assess()
                if looked is None:
                    return {"state": "", "assesses": False}
                found = looked
            self.looks[codename] = (time.monotonic(), found)
            keys = {w.key for w in headset.workflows()}
            return {
                "state": found.state,
                "system": found.system,
                "version": found.version,
                "facts": [list(fact) for fact in found.facts],
                "workflows": [w for w in found.workflows if w in keys],
                "note": found.note,
                "assesses": True,
            }

        return Later(work)

    def _releases(self, message: dict[str, Any]) -> Later:
        codename = str(message.get("codename", ""))
        known = catalogue.lookup(codename)
        if known is None:
            msg = f"{codename!r} has no releases to download"
            raise RefusedError(msg)
        development = codename in catalogue.IN_DEVELOPMENT

        def work() -> dict[str, Any]:
            branches: list[str] = [catalogue.MAIN]
            if self.demo:
                branches = list(DEMO_BRANCHES)
            else:
                with contextlib.suppress(OSError, ValueError):  # offline: main, as ever
                    branches = catalogue.branches(known) or branches
            if development:  # no releases yet: only its preview
                found: list[dict[str, Any]] = []
            elif self.demo:
                found = [{"version": v, "prerelease": p, "problem": ""} for v, p in DEMO_RELEASES]
            else:
                found = [
                    {"version": r.version, "prerelease": r.prerelease, "problem": r.problem}
                    for r in catalogue.releases(known)
                ]
            record = self.record(codename)
            return {
                "releases": found,
                "development": development,
                "branches": branches,
                "record": {k: record.get(k) for k in ("tag", "channel", "pinned", "branch")},
            }

        return Later(work)

    def wanted(self, message: dict[str, Any], known: catalogue.Known) -> tuple[str, str, str]:
        """Return what a download asks for: its channel, version and branch (a branch is a preview of it), or refuse."""
        channel = str(message.get("channel") or catalogue.STABLE)
        if channel not in catalogue.CHANNELS:
            msg = f"channel is one of {', '.join(catalogue.CHANNELS)}"
            raise RefusedError(msg)
        wanted = str(message.get("version") or "")
        branch = str(message.get("branch") or "")
        if branch:
            problem = catalogue.branch_problem(branch)
            if problem:
                raise RefusedError(problem)
            channel, wanted = catalogue.PREVIEW, ""
        if known.codename in catalogue.IN_DEVELOPMENT and (channel != catalogue.PREVIEW or wanted):
            msg = f"the {known.name} is in development: it has no releases yet, only previews"
            raise RefusedError(msg)
        return channel, wanted, branch

    def _download(self, message: dict[str, Any]) -> dict[str, Any]:
        codename = str(message.get("codename", ""))
        known = catalogue.lookup(codename)
        if known is None:
            msg = f"{codename!r} has no release to download yet"
            raise RefusedError(msg)
        if self.checkout(codename):
            msg = f"devices/{codename} is a development checkout: update it with git, it is not replaced"
            raise RefusedError(msg)
        self.refuse_if_busy()
        channel, wanted, branch = self.wanted(message, known)
        source: DemoDownload | Download
        if self.demo:
            preview_of = branch or catalogue.MAIN
            tag = wanted or (preview_of if channel == catalogue.PREVIEW else DEMO_RELEASES[0][0])
            source = DemoDownload(known.name, tag, pace=self.pace)

            def done(code: int) -> None:
                if code == 0:
                    record = {"tag": tag, "channel": channel, "pinned": bool(wanted)}
                    if channel == catalogue.PREVIEW:
                        record["branch"] = preview_of
                    self.demo_downloaded[codename] = record

        else:
            source = Download(codename, channel, wanted, self.root, branch)

            def done(_code: int) -> None:
                self.registry = self.rediscover()
                headsets.settle(self.registry)  # a newer release's files from the earlier layout

        self.after.append(source.start)
        return self.start_job("download", codename, source, done)

    def _updates(self, _message: dict[str, Any]) -> Later:
        def work() -> dict[str, Any]:
            found: dict[str, str] = {}
            for codename in (*catalogue.CATALOGUE, *catalogue.IN_DEVELOPMENT):
                if self.demo:
                    if codename in self.registry.headsets and codename not in self.demo_downloaded:
                        found[codename] = DEMO_RELEASES[0][0]
                    continue
                with contextlib.suppress(LookupError, ValueError, OSError):  # offline: no updates known
                    newer = catalogue.update(codename, self.root)
                    if newer is not None:
                        found[codename] = newer.version
            return {"updates": found}

        return Later(work)

    def _app_update(self, _message: dict[str, Any]) -> Later:
        installs = (CODE / BUNDLED).is_file()  # the installed app replaces itself; a folder shows the release

        def work() -> dict[str, Any]:
            if self.demo:
                wanted = self.environ.get("OVERPRESSURE_DEMO_APP_UPDATE") == "1"
                return {"update": DEMO_APP_UPDATE.as_dict() if wanted else None, "installs": True}
            try:
                found = appupdate.check()
            except (OSError, ValueError):  # offline, or GitHub answered nonsense: no update known
                found = None
            return {"update": found.as_dict() if found else None, "installs": installs}

        return Later(work)

    # -- a headset's workflows: the plan, runs, the finished page ----------------------------
    def _plan(self, message: dict[str, Any]) -> Later:
        headset = self.headset(message)
        workflow = str(message.get("workflow") or INSTALL)
        self.refuse_if_busy()
        engine = self.engines(headset.info.codename, headset.info.name, workflow)

        def work() -> dict[str, Any]:
            engine.start(["--plan"])
            stages: list[dict[str, Any]] = []
            status: dict[str, str] = {}
            earlier: dict[str, Any] | None = None
            while True:
                try:
                    kind, value = engine.items.get(timeout=PLAN_SECONDS)
                except queue.Empty:
                    engine.end()  # a plan that hangs: its engine does not stay behind
                    msg = f"the headset's plan did not come within {PLAN_SECONDS} s"
                    raise RefusedError(msg) from None
                if kind == "exit":
                    break
                with contextlib.suppress(ValueError):
                    event = json.loads(str(value))
                    if event.get("event") == "plan":
                        stages = event["stages"]
                    elif event.get("event") == "task":
                        status[event["task"]] = event["status"]
                    elif event.get("event") == "earlier":
                        earlier = {k: v for k, v in event.items() if k != "event"}
            for stage in stages:
                for task in stage["tasks"]:
                    task["status"] = status.get(task["id"], "pending")
            return {"stages": stages, "earlier": earlier, "questions": self.questions(headset, workflow)}

        return Later(work)

    def _start(self, message: dict[str, Any]) -> dict[str, Any]:
        self.refuse_if_busy()
        if not disclaimer.accepted(self.environ):
            msg = "the disclaimer is not accepted"
            raise RefusedError(msg)
        headset = self.headset(message)
        workflow = str(message.get("workflow") or INSTALL)
        if workflow not in {w.key for w in headset.workflows()}:
            msg = f"the {headset.info.name} has no workflow {workflow!r}"
            raise RefusedError(msg)
        problem = self.workflow_problem(headset, workflow)
        if problem:
            raise RefusedError(problem)
        extra = ["--restart", str(message["restart"])] if message.get("restart") else []
        early = self.early_answers(headset, workflow, message.get("answers")) if "answers" in message else None
        run = f"run-{next(self.ids)}"
        engine = self.engines(headset.info.codename, headset.info.name, workflow)
        self.run, self.engine = run, engine

        def begin() -> None:
            threading.Thread(target=self._pump_run, args=(run, engine), daemon=True).start()
            engine.start(extra, early)

        self.after.append(begin)
        return {"run": run}

    def _pump_run(self, run: str, engine: ChildEngine | DemoEngine) -> None:
        """Pass RUN's events on until its engine exits; then the next thing may start."""
        while True:
            kind, value = engine.items.get()
            if kind == "exit":
                with self.lock:
                    self.run, self.engine = None, None
                self.write({"event": "exited", "run": run, "code": value})
                return
            text = str(value).rstrip("\n")
            try:
                event = json.loads(text)
            except ValueError:
                event = None
            if isinstance(event, dict) and "event" in event:
                self.write({**event, "run": run})
            elif text:
                self.write({"event": "output", "run": run, "line": text})  # not an event: the engine's own words

    def _current(self, message: dict[str, Any]) -> ChildEngine | DemoEngine:
        if self.engine is None or message.get("run") != self.run:
            msg = f"no run {message.get('run')!r} under way"
            raise RefusedError(msg)
        return self.engine

    def _answer(self, message: dict[str, Any]) -> dict[str, Any]:
        engine = self._current(message)
        values = message.get("values") if isinstance(message.get("values"), dict) else {}
        reply = {"answer": message.get("answer"), "accepted": message.get("accepted") is True, "values": values}
        engine.send(json.dumps(reply))
        return {}

    def _stop(self, message: dict[str, Any]) -> dict[str, Any]:
        self._current(message).stop()
        return {}

    def _finished_page(self, message: dict[str, Any]) -> dict[str, Any]:
        headset = self.headset(message)
        page = headset.finished_page(str(message.get("workflow") or INSTALL))
        workflows = {w.key for w in headset.workflows()}
        steps = {s.key for s in headset.steps()}
        actions = [
            {"label": a.label, "workflow": a.workflow if a.workflow in workflows else "", "step": a.step}
            for a in page.actions
            if a.workflow in workflows or a.step in steps
        ]
        return {"title": page.title, "text": page.text, "actions": actions}

    # -- jobs: what runs besides a run -------------------------------------------------------
    def start_job(
        self,
        kind: str,
        codename: str,
        source: Any,  # noqa: ANN401  # one of the sources Job names
        done: Callable[[int], None] | None = None,
        *,
        writes: bool = False,
    ) -> dict[str, Any]:
        """Make SOURCE the job KIND for CODENAME, read once its answer is out; return its id."""
        job = Job(f"job-{next(self.ids)}", kind, codename, source, done, writes)
        self.job = job
        self.after.append(lambda: threading.Thread(target=self._pump_job, args=(job,), daemon=True).start())
        return {"job": job.id}

    def _pump_job(self, job: Job) -> None:
        """Pass JOB's lines on as events until it exits."""
        last_error = ""
        while True:
            kind, value = job.source.items.get()
            if kind == "exit":
                code = int(value)
                if job.done is not None:
                    job.done(code)
                with self.lock:
                    self.job = None
                self.write({"event": "job-ended", "job": job.id, "kind": job.kind, "code": code, "error": last_error})
                return
            text = str(value).rstrip("\n")
            found = progress.parse(text)
            if found is not None:
                fraction, what = found
                self.write({"event": "job-progress", "job": job.id, "fraction": fraction, "text": what})
            elif text.strip():
                if text.startswith("error:"):
                    last_error = text.removeprefix("error:").strip()
                self.write({"event": "job-line", "job": job.id, "line": text})

    def _stop_job(self, message: dict[str, Any]) -> dict[str, Any]:
        job = self.job
        if job is None or message.get("job") != job.id:
            msg = f"no job {message.get('job')!r} under way"
            raise RefusedError(msg)
        if not hasattr(job.source, "stop"):
            msg = "this job finishes by itself"
            raise RefusedError(msg)
        job.source.stop()
        return {}

    # -- the backup and the logs -------------------------------------------------------------
    def _backup(self, message: dict[str, Any]) -> dict[str, Any]:
        headset = self.headset(message)
        if self.demo:
            return {"supported": True, "present": True, "folder": "stock-demo", "backups": self.demo_backups}
        here = headset.backup_set()
        if here is None:
            return {"supported": False, "present": False, "folder": "", "backups": []}
        listed = [
            {"name": k.name, "size": k.size, "made": round(k.made), "ours": k.ours, "active": k.active}
            for k in backup.kept(here)
        ]
        present = (here.folder / "manifest.json").is_file()
        return {"supported": True, "present": present, "folder": here.folder.name, "backups": listed}

    def _backup_job(self, message: dict[str, Any], action: str) -> dict[str, Any]:
        headset = self.headset(message)
        path = str(message.get("path") or message.get("name") or "").strip()
        if not path:
            msg = "no backup chosen" if action == "use" else "no file chosen"
            raise RefusedError(msg)
        name = str(message.get("name") or "").strip() if action == "export" else ""
        self.refuse_if_busy()
        codename = headset.info.codename
        job = (
            DemoBackupJob(codename, action, path, name=name, pace=self.pace)
            if self.demo
            else BackupJob(codename, action, path, name=name)
        )
        if self.demo and action == "use":
            self.demo_backups = [{**b, "active": b["name"] == path} for b in self.demo_backups]
        self.after.append(job.start)
        return self.start_job(action, codename, job)

    def _backup_use(self, message: dict[str, Any]) -> dict[str, Any]:
        return self._backup_job(message, "use")

    def _backup_delete(self, message: dict[str, Any]) -> dict[str, Any]:
        headset = self.headset(message)
        name = str(message.get("name") or "").strip()
        self.refuse_if_busy()
        if self.demo:
            chosen = next((b for b in self.demo_backups if b["name"] == name), None)
            if chosen is None or chosen["active"]:
                msg = "the demo keeps its way back"
                raise RefusedError(msg)
            self.demo_backups = [b for b in self.demo_backups if b["name"] != name]
            return {}
        here = headset.backup_set()
        if here is None:
            msg = f"the {headset.info.name} keeps no backup in overpressure"
            raise RefusedError(msg)
        try:
            backup.delete(here, name)
        except (OSError, ValueError) as exc:
            raise RefusedError(str(exc)) from exc
        return {}

    def _backup_export(self, message: dict[str, Any]) -> dict[str, Any]:
        return self._backup_job(message, "export")

    def _backup_import(self, message: dict[str, Any]) -> dict[str, Any]:
        return self._backup_job(message, "import")

    def _save_logs(self, message: dict[str, Any]) -> dict[str, Any]:
        return self._backup_job(message, "logs")

    # -- Advanced mode: steps and checks -----------------------------------------------------
    def steps_of(self, headset: Headset, key: str, values: object) -> Steps:
        """Return the steps model at HEADSET's step KEY with VALUES set (they stay, per headset and step)."""
        model = Steps(self.registry, headset)
        model.values = self.values
        if not model.select(key) or model.step() is None:
            msg = f"the {headset.info.name} has no step {key!r}"
            raise RefusedError(msg)
        for name, value in (values if isinstance(values, dict) else {}).items():
            model.set_value(str(name), str(value))
        return model

    def _steps(self, message: dict[str, Any]) -> dict[str, Any]:
        headset = self.headset(message)
        model = Steps(self.registry, headset)
        model.values = self.values
        by_key = {s.key: s for s in model.steps()}
        groups = []
        for group, entries in model.groups():
            items: list[dict[str, Any]] = []
            for entry in entries:
                step = by_key.get(entry.key)
                if step is None:  # the dependency checks
                    items.append({"key": entry.key, "title": entry.title, "checks": True})
                    continue
                values = model.values_of(step)
                params = [
                    {
                        "name": p.name,
                        "label": p.label,
                        "kind": p.kind,
                        "choices": list(p.choices),
                        "help": p.help,
                        "value": values.get(p.name, p.default),
                        "browse": browse(step, p),
                    }
                    for p in step.params
                ]
                items.append(
                    {
                        "key": step.key,
                        "title": step.title,
                        "help": model.help(step),
                        "writes": step.writes,
                        "linux_root": step.linux_root,
                        "params": params,
                        "checks": False,
                    }
                )
            groups.append({"group": group, "steps": items})
        return {"groups": groups}

    def _command(self, message: dict[str, Any]) -> dict[str, Any]:
        model = self.steps_of(self.headset(message), str(message.get("step", "")), message.get("values"))
        return {"command": model.command(), "problem": model.problem()}

    def _run_step(self, message: dict[str, Any]) -> dict[str, Any]:
        headset = self.headset(message)
        model = self.steps_of(headset, str(message.get("step", "")), message.get("values"))
        problem = model.problem()
        if problem:
            raise RefusedError(problem)
        self.refuse_if_busy()
        step = model.step()
        if step is not None and step.writes and not disclaimer.accepted(self.environ):
            msg = "the disclaimer is not accepted"
            raise RefusedError(msg)
        argv = model.argv()
        process: DemoProcess | StepProcess = DemoProcess(pace=self.pace) if self.demo else StepProcess()
        answer = self.start_job("step", headset.info.codename, process, writes=step is not None and step.writes)
        command = "$ " + model.command()
        self.after.append(lambda: self.write({"event": "job-line", "job": answer["job"], "line": command}))
        self.after.append(lambda: process.start(argv))
        return answer

    def _checks(self, message: dict[str, Any]) -> Later:
        headset = self.headset(message)

        def work() -> dict[str, Any]:
            checks = demo_checks(headset) if self.demo else doctor.run(headset)
            return {
                "checks": [
                    {"name": c.name, "needed_for": c.needed_for, "status": c.status, "detail": c.detail, "fix": c.fix}
                    for c in checks
                ]
            }

        return Later(work)

    # -- carry-over from an earlier folder ---------------------------------------------------
    def first_setup(self) -> bool:
        """Tell whether the app starts with its first setup (an earlier overpressure's data) after the disclaimer.

        The app's data folder, fresh and undecided, always does: it asks for the earlier folder. A release's fresh
        folder does when there is an earlier one beside it. The demo, with OVERPRESSURE_DEMO_CARRY_OVER 1 or ask.
        """
        if self.demo:
            return self.environ.get("OVERPRESSURE_DEMO_CARRY_OVER", "") in ("1", "ask")
        if not carryover.fresh(self.root):
            return False
        return self.app_data() or carryover.previous(self.root) is not None

    def app_data(self) -> bool:
        """Tell whether the root is the app's data folder, apart from overpressure's own files."""
        return self.root.resolve() != CODE.resolve()

    def _carry_over(self, _message: dict[str, Any]) -> Later:
        def work() -> dict[str, Any]:
            if self.demo:  # OVERPRESSURE_DEMO_CARRY_OVER: 1 offers an earlier folder, ask asks for one (the app's)
                time.sleep(0.8 * self.pace)  # the search, as it takes in a full home folder
                wish = self.environ.get("OVERPRESSURE_DEMO_CARRY_OVER", "")
                old = self.root.parent / DEMO_EARLIER
                offered = wish == "1"
                return {
                    "from": str(old) if offered else "",
                    "question": carryover.question(old) if offered else "",
                    "ask": wish == "ask",
                }
            # The app's data folder has no earlier folder beside it: it looks where a portable zip usually is, and
            # asks for the folder (ask) when it finds none.
            app = self.app_data()
            found = carryover.previous(self.root, carryover.portable_places() if app else ())
            return {
                "from": str(found) if found else "",
                "question": carryover.question(found) if found else "",
                "ask": app and carryover.fresh(self.root),
            }

        return Later(work)

    def _carry_check(self, message: dict[str, Any]) -> dict[str, Any]:
        old = Path(str(message.get("from", ""))).expanduser()
        if self.demo:
            return {"from": str(old), "question": carryover.question(old)}
        problem = carryover.check(old, self.root)
        if problem:
            raise RefusedError(problem)
        return {"from": str(old), "question": carryover.question(old)}

    def _carry(self, message: dict[str, Any]) -> dict[str, Any]:
        old = Path(str(message.get("from", "")))
        self.refuse_if_busy()
        if self.demo:
            source: CarryJob | DemoCarry = DemoCarry(pace=self.pace)
        else:
            problem = carryover.check(old, self.root)
            if problem:
                raise RefusedError(problem)
            source = CarryJob(old, self.root)

        def done(code: int) -> None:
            if code == 0 and not self.demo:
                self.registry = self.rediscover()  # the headsets that came with it
                headsets.settle(self.registry)

        self.after.append(source.start)
        return self.start_job("carry", "", source, done)

    def _decline_carry_over(self, message: dict[str, Any]) -> dict[str, Any]:
        if not self.demo:
            carryover.decline(Path(str(message.get("from", ""))), self.root)
        return {}

    REQUESTS: ClassVar[dict[str, Callable[[Server, dict[str, Any]], Any]]] = {
        "hello": _hello,
        "settings": _settings,
        "set_settings": _set_settings,
        "open_folder": _open_folder,
        "accept_disclaimer": _accept_disclaimer,
        "headsets": _headsets,
        "assess": _assess,
        "releases": _releases,
        "download": _download,
        "updates": _updates,
        "app_update": _app_update,
        "plan": _plan,
        "start": _start,
        "answer": _answer,
        "stop": _stop,
        "finished_page": _finished_page,
        "stop_job": _stop_job,
        "backup": _backup,
        "backup_export": _backup_export,
        "backup_import": _backup_import,
        "backup_use": _backup_use,
        "backup_delete": _backup_delete,
        "save_logs": _save_logs,
        "steps": _steps,
        "command": _command,
        "run_step": _run_step,
        "checks": _checks,
        "carry_over": _carry_over,
        "carry_check": _carry_check,
        "carry": _carry,
        "decline_carry_over": _decline_carry_over,
    }


USAGE = """usage: overpressure serve --json [--demo | --demo-fresh]

  --json         JSON lines both ways (the only mode): the app's requests on stdin, answers and events on stdout
  --demo         nothing runs: fake engines, steps, checks, downloads and backups; the install starts as if an
                 earlier run had done all but its last stage
  --demo-fresh   the same, with nothing done before"""


def main(args: list[str], registry: Registry | None = None) -> int:
    """Run the server on stdin and stdout until stdin ends."""
    if args[:1] in (["-h"], ["--help"]):
        print(USAGE)
        return 0
    if "--json" not in args or any(a not in ("--json", "--demo", "--demo-fresh") for a in args):
        print(USAGE, file=sys.stderr)
        return 2
    for stream in (sys.stdin, sys.stdout):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")
    fresh = "--demo-fresh" in args
    demo = fresh or "--demo" in args
    server = Server(
        registry if registry is not None else discover(),
        sys.stdout,
        demo=demo,
        engines=demo_engines(recorded=not fresh) if demo else None,
    )
    return server.serve(sys.stdin)

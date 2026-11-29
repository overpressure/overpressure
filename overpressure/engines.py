# SPDX-License-Identifier: Unlicense
"""The app's child processes: the install engine, a backup's export, import or check, the logs, and the demo's fakes.

The app's server (serve.py) runs ``overpressure install --json`` as a child (ChildEngine), reads its
events (docs/tool.md, "The installer") line by line on a thread and answers its asks on the child's stdin, so
whatever the app does a terminal does too, and the engine alone decides when it is safe to stop. A backup job
runs ``overpressure backup`` or ``support-bundle`` the same way. --demo's fakes (DemoEngine,
DemoBackupJob) send the same lines without touching anything.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import subprocess
import sys
import threading
import time
from typing import TYPE_CHECKING, Any, ClassVar

from overpressure import REPO, progress
from overpressure.headset import INSTALL
from overpressure.install import STOPPED_BETWEEN, STOPPED_NOTHING, Part, part_spans

if TYPE_CHECKING:
    from collections.abc import Iterator

#: Task states as the engine sends them; skipped means its output was already there.
PENDING, RUNNING, DONE, SKIPPED, FAILED = "pending", "running", "done", "skipped", "failed"

STOPPED = "stopped"

#: An engine's queue item: ("line", text) or ("exit", return code), also a step's program's.
Item = tuple[str, str | int]


# -- engines: the child process, or the demo -------------------------------------------------
class ChildEngine:
    """The install engine as a child process: its output lines into a queue, answers on stdin."""

    def __init__(self, codename: str | None, workflow: str = INSTALL) -> None:
        """Run the engine's WORKFLOW for the headset CODENAME (else the engine's own choice)."""
        self.device = ["--device", codename] if codename else []
        self.workflow = ["--workflow", workflow] if workflow != INSTALL else []
        self.items: queue.Queue[Item] = queue.Queue()
        self.proc: subprocess.Popen[str] | None = None

    def argv(self, extra: list[str]) -> list[str]:
        """Return the engine's command line."""
        return [sys.executable, "-m", "overpressure", *self.device, "install", *self.workflow, "--json", *extra]

    def start(self, extra: list[str], early: dict[str, dict] | None = None) -> None:
        """Start a run with EXTRA arguments (a mode, a restart); EARLY answers its questions (install --early).

        The early answers are the first line on its stdin: a secret among them never is in a command line.
        """
        if early is not None:
            extra = [*extra, "--early"]
        env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
        # Its own hidden console on Windows: no window of its own, and the terminal's Ctrl-C stays out.
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.proc = subprocess.Popen(  # noqa: S603  # this Python and fixed arguments, no shell
            self.argv(extra),
            cwd=REPO,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
            creationflags=flags,
        )
        if early is not None:
            self.send(json.dumps({"early": early}))
        threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()

    def _read(self, proc: subprocess.Popen[str]) -> None:
        for line in proc.stdout or ():
            self.items.put(("line", line))
        code = proc.wait()
        for pipe in (proc.stdout, proc.stdin):
            if pipe is not None:
                with contextlib.suppress(OSError):
                    pipe.close()
        self.items.put(("exit", code))

    def send(self, line: str) -> None:
        """Send one line (an answer) to the engine."""
        if self.proc is not None and self.proc.stdin is not None:
            with contextlib.suppress(OSError, ValueError):  # it has exited: its exit event follows
                self.proc.stdin.write(line + "\n")
                self.proc.stdin.flush()

    def stop(self) -> None:
        """Ask the engine to stop: a closed stdin; it stops at its next wait, after a write under way."""
        if self.proc is not None and self.proc.stdin is not None:
            with contextlib.suppress(OSError, ValueError):
                self.proc.stdin.close()

    def end(self) -> None:
        """End an engine that has confirmed it stopped (its finished event) but not exited."""
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()


#: The demo's tasks of parts: the system's build and install, as the PICO 4's (its build tells nothing).
DEMO_PARTS: dict[str, tuple[Part, ...]] = {
    "system": (
        Part("Send the downloads", "about 3 min"),
        Part("Build the system", "about 8 min"),
        Part("Write it to the headset", "about 3 min"),
        Part("Start it", "about 1 min"),
    ),
}
#: Each part's progress in the demo: None for one that tells nothing.
DEMO_PART_TEXTS = ("{n} of 3006 MiB", None, "writing super: {n} of 1782 MiB", "starting the installed system")


class DemoEngine:
    """A fake engine for --demo: every stage, a note, each kind of ask, progress, a failure and a retry.

    RECORDED starts as if an earlier run had done every stage but the last (the start page shows);
    it stops as the engine does: at once, except in a task that writes, which finishes first.
    """

    STAGES = (
        (
            "computer",
            "Check this computer",
            "What the install needs on this computer, fetched or explained.",
            (
                ("doctor", "Programs this computer needs", "a few seconds", False),
                ("tools", "Host tools", "about 1 min", False),
                ("unlock-files", "Unlock files", "about 2 min", False),
            ),
        ),
        (
            "connect",
            "Connect your headset",
            "Turn on developer mode and USB debugging, then plug it in.",
            (
                ("find", "Find the headset", "", False),
                ("identity", "Check the headset", "a few seconds", False),
            ),
        ),
        (
            "prepare",
            "Prepare your headset",
            "A backup first, then the bootloader is unlocked and the maintenance system made from the backup.",
            (
                ("backup", "Back up the headset", "about 20 min", True),
                ("abl", "Engineering bootloader", "about 1 min", True),
                ("unlock", "Unlock", "about 1 min", True),
                ("images", "Maintenance system and boot images", "about 5 min", False),
                ("stage1", "Maintenance system", "about 2 min", True),
            ),
        ),
        (
            "install",
            "Install",
            "The headset builds the system itself, it goes on, then a check that it starts.",
            (
                ("wifi", "Wi-Fi", "optional", True),
                ("system", "Build and install the system", "about 15 min", True),
                ("check", "Acceptance check", "about 2 min", False),
            ),
        ),
    )

    #: The other workflows' stages, shorter: what each does in the demo.
    WORKFLOWS: ClassVar[dict[str, tuple]] = {
        "upgrade": (
            (
                "build",
                "Prepare the upgrade",
                "This version's maintenance system and boot images, made from your backup.",
                (("images", "Maintenance system and boot images", "a few minutes", False),),
            ),
            (
                "install",
                "Install the upgrade",
                "The headset builds the new system and it goes on; your data stays.",
                (
                    ("stage1", "Update the maintenance system", "about 3 min", True),
                    ("system", "Build and install the system", "about 10 min", True),
                    ("check", "Acceptance check", "about 2 min", False),
                ),
            ),
        ),
        "restore": (
            (
                "backup",
                "Check the backup",
                "Every file of the backup, checked.",
                (("verify-backup", "Check the backup", "about 5 min", False),),
            ),
            (
                "restore",
                "Restore its own system",
                "The headset's own system goes back from the backup.",
                (("system", "Its own system", "about 20 min", True),),
            ),
            (
                "stock-setup",
                "Set its system up",
                "The headset's own setup and USB debugging, on the headset.",
                (("stock-setup", "Its own setup", "about 10 min", False),),
            ),
            (
                "bootloader",
                "Stock bootloader",
                "The headset's own bootloader goes back.",
                (("restore-abl", "Stock bootloader", "about 10 min", True),),
            ),
        ),
        "check": (
            (
                "checks",
                "Check the headset",
                "The installed system's checks, one by one; nothing on the headset changes.",
                (
                    ("boot", "It starts", "a few seconds", False),
                    ("session", "The VR session", "about 1 min", False),
                    ("controllers", "Controllers", "about 1 min", False),
                    ("tracking", "Tracking", "about 2 min", False),
                ),
            ),
        ),
        "rescue": (
            (
                "backup",
                "Check the backup",
                "Every file of the backup, checked.",
                (("verify-backup", "Check the backup", "about 5 min", False),),
            ),
            (
                "rescue",
                "Write its own system back",
                "The headset's own system goes back over whatever is on it.",
                (("system", "Its own system", "about 20 min", True),),
            ),
        ),
    }
    #: A workflow the demo has no stages for: one short stage.
    OTHER: ClassVar[tuple] = (
        ("run", "Run", "What the workflow does, in the demo.", (("work", "Work", "a few seconds", False),)),
    )

    def __init__(
        self,
        *,
        pace: float = 1.0,
        recorded: bool = False,
        codename: str = "demo",
        name: str = "headset",
        workflow: str = INSTALL,
    ) -> None:
        """Walk through the plan; PACE scales the pauses (0 in tests); RECORDED: every stage but the last done.

        The plan names the headset CODENAME and NAME: the window's chosen one; WORKFLOW picks the
        install's stages or another workflow's (never recorded).
        """
        self.headset = {"codename": codename, "name": name}
        self.workflow = workflow
        self.stages = self.STAGES if workflow == INSTALL else self.WORKFLOWS.get(workflow, self.OTHER)
        self.pace = pace
        self.items: queue.Queue[Item] = queue.Queue()
        self.answers: queue.Queue[str | None] = queue.Queue()
        recorded = recorded and workflow == INSTALL
        self.done: set[str] = {t[0] for s in self.stages[:-1] for t in s[3]} if recorded else set()
        self.writes = {t[0] for s in self.stages for t in s[3] if t[3]}
        self.failed_once = False
        self.early: dict[str, dict] = {}
        self.stopping = threading.Event()
        # How the last run ended, as the engine records it: the recorded one stopped a day ago.
        self.last: dict[str, Any] | None = None
        if recorded:
            yesterday = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - 86400))
            first = self.stages[-1][3][0][0]
            self.last = {"status": STOPPED, "task": first, "error": "", "where": STOPPED_BETWEEN, "at": yesterday}

    def start(self, extra: list[str], early: dict[str, dict] | None = None) -> None:
        """Start a run; EXTRA ["--plan"] only shows the plan, ["--restart", STAGE] forgets from STAGE on.

        EARLY answers its asks before they come, as the engine's --early does.
        """
        self.early = dict(early or {})
        self.stopping.clear()
        # An answer left from a stop (or an unanswered ask) belongs to the last run, not to this one's asks.
        self.answers = queue.Queue()
        threading.Thread(target=self._run, args=(extra,), daemon=True).start()

    def send(self, line: str) -> None:
        """Take an answer."""
        self.answers.put(line)

    def stop(self) -> None:
        """Stop at the next pause, as the engine does at its next wait; a task that writes finishes first."""
        self.stopping.set()
        self.answers.put(None)

    def end(self) -> None:
        """Nothing to end: the demo's thread exits by itself."""

    def _emit(self, event: str, **fields: object) -> None:
        self.items.put(("line", json.dumps({"event": event, **fields})))

    def _pause(self, seconds: float, *, writes: bool = False) -> bool:
        if writes:  # a child that writes is never cut off
            time.sleep(seconds * self.pace)
            return True
        return not self.stopping.wait(seconds * self.pace)

    def _ask(self, ask_id: str, kind: str, **fields: object) -> dict[str, Any] | None:
        reply = self.early.pop(ask_id, None)
        if reply is None:
            self._emit("ask", id=ask_id, kind=kind, **fields)
            line = self.answers.get()
            reply = json.loads(line) if line else None
        return reply if reply and reply.get("accepted") else None

    def _instruct(self, ask_id: str, task: str, title: str, text: str, seconds: float) -> bool:
        """Show an instruction and wait it out, as the engine's instruct_until does; False when stopped."""
        self._emit("instruct", id=ask_id, task=task, title=title, text=text)
        waited = self._pause(seconds)
        self._emit("instruct", id=ask_id, task=task, done=True)
        return waited

    def _run(self, extra: list[str]) -> None:
        plan = [
            {
                "id": s,
                "title": t,
                "summary": m,
                # The estimates in seconds as the engine sends them: what the ready page adds up.
                "tasks": [
                    {
                        "id": i,
                        "title": n,
                        "estimate": e,
                        "writes": w,
                        "seconds": progress.estimate_seconds(e),
                        "parts": [
                            {"title": p.title, "estimate": p.estimate, "share": span[1]}
                            for p, span in zip(DEMO_PARTS.get(i, ()), part_spans(DEMO_PARTS.get(i, ())), strict=True)
                        ],
                    }
                    for i, n, e, w in tasks
                ],
            }
            for s, t, m, tasks in self.stages
        ]
        self._emit("plan", headset=self.headset, workflow=self.workflow, stages=plan)
        if extra == ["--plan"]:
            for stage, _title, _summary, tasks in self.stages:
                for task, *_ in tasks:
                    self._emit("task", stage=stage, task=task, status=self._recorded(task))
            if self.last:
                self._emit("earlier", **self.last)
            self.items.put(("exit", 0))
            return
        if extra[:1] == ["--restart"]:
            ids = [stage[0] for stage in self.stages]
            for stage in self.stages[ids.index(extra[1]) :]:
                self.done -= {task[0] for task in stage[3]}
        status, where = self._install(plan)
        if status == DONE:
            end = {"status": DONE, "task": None, "error": "", "where": ""}
        elif status == STOPPED:
            end = {"status": STOPPED, "task": where[0], "error": "", "where": where[1]}
        else:
            end = {"status": FAILED, "task": status, "error": where[0], "where": where[1]}
        self._emit("finished", **end)
        if self.workflow == INSTALL:  # the others change nothing in the demo: they start afresh
            self.last = {**end, "at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())}
        self.items.put(("exit", 0))

    def _recorded(self, task: str) -> str:
        """Return TASK's status as the last run left it."""
        if task in self.done:
            return DONE
        failed = self.last and self.last["status"] == FAILED and self.last["task"] == task
        return FAILED if failed else PENDING

    def _install(self, plan: list[dict[str, Any]]) -> tuple[str, tuple[str, str]]:
        for stage in plan:
            for task in stage["tasks"]:
                result = self._task(stage["id"], task["id"])
                if result is not None:
                    return result
        return DONE, ("", "")

    def _stopped(self, stage: str, task: str, where: str) -> tuple[str, tuple[str, str]]:
        """Return a stop in TASK, as the engine records it: the task pending again."""
        self._emit("task", stage=stage, task=task, status=PENDING)
        return STOPPED, (task, where)

    def _parts(self, stage: str, task: str) -> tuple[str, tuple[str, str]] | None:
        """Walk TASK's parts as the engine reports them: each its own fraction, the bar across them."""
        spans = part_spans(DEMO_PARTS[task])
        steps = 6
        for index, (start, share) in enumerate(spans):
            for n in range(1, steps + 1):
                if not self._pause(0.3, writes=True):
                    return self._stopped(stage, task, STOPPED_NOTHING)
                words = DEMO_PART_TEXTS[index % len(DEMO_PART_TEXTS)]
                own = None if words is None or index == len(spans) - 1 else n / steps
                self._emit(
                    "progress",
                    task=task,
                    fraction=start + share * (own or 0.0),
                    text=(words or "building pico4-base").format(n=n * 300),
                    part=index,
                    part_fraction=own,
                )
                self._emit("log", task=task, line=f"demo output {index + 1}.{n}")
        self.done.add(task)
        self._emit("task", stage=stage, task=task, status=DONE)
        return None

    def _task(self, stage: str, task: str) -> tuple[str, tuple[str, str]] | None:  # noqa: C901, PLR0911, PLR0912  # the demo's script
        if task in self.done:
            self._emit("task", stage=stage, task=task, status=DONE)
            return None
        if not self._pause(0.3):
            return self._stopped(stage, task, STOPPED_BETWEEN)
        writes = task in self.writes
        self._emit("task", stage=stage, task=task, status=RUNNING)
        if task == "find" and not self._ask(
            "plug-in",
            "action",
            title="Plug in your headset",
            text="On the headset, turn on developer mode and USB debugging, then connect it with its USB cable.",
            accept="Done",
            decline="Cancel",
        ):
            return self._stopped(stage, task, STOPPED_NOTHING)
        if task == "backup" and not self._ask(
            "consent",
            "confirm",
            title="Erase the headset?",
            text="Everything on the headset is erased: apps, games, accounts and settings. A backup of its system "
            "is saved on this computer first.",
            accept="Erase and continue",
            decline="Cancel",
        ):
            return self._stopped(stage, task, STOPPED_NOTHING)
        if task == "wifi":
            reply = self._ask(
                "wifi",
                "form",
                title="Wi-Fi",
                text="Optional: the headset joins this network when it starts.",
                fields=[
                    {"name": "ssid", "label": "Network name", "secret": False, "optional": True},
                    {"name": "password", "label": "Password", "secret": True, "optional": True},
                ],
                accept="Continue",
                decline="Cancel",
            )
            if reply is None:
                return self._stopped(stage, task, STOPPED_NOTHING)
            self._emit("log", task=task, line="network: " + (reply["values"].get("ssid") or "(none)"))
        if task == "unlock":
            self._emit("note", task=task, level="warning", text="Keep the cable in until the headset restarts.")
            if self.failed_once and not self._instruct(
                "replug",
                task,
                "Plug the headset in again",
                "This computer has not seen the headset for a while. Unplug the USB cable from the headset, wait a "
                "few seconds and plug it in again: the installer goes on by itself once it sees the headset.",
                3,
            ):
                return self._stopped(stage, task, STOPPED_NOTHING)
        if task in DEMO_PARTS:
            return self._parts(stage, task)
        steps = 10
        for n in range(1, steps + 1):
            if not self._pause(0.3 if writes else 0.15, writes=writes):
                return self._stopped(stage, task, STOPPED_NOTHING)
            if writes:
                self._emit("progress", task=task, fraction=n / steps, text=f"{n * 3} of {steps * 3} MB")
            else:
                self._emit("progress", task=task, fraction=None, text=f"part {n} of {steps}")
            self._emit("log", task=task, line=f"demo output {n}")
        if task == "unlock" and not self.failed_once:
            self.failed_once = True
            self._emit("task", stage=stage, task=task, status=FAILED)
            return task, (
                "The headset did not come back in fastboot mode.",
                "The headset is in fastboot mode and its backup is saved; nothing on it has changed. Press Retry.",
            )
        self.done.add(task)
        self._emit("task", stage=stage, task=task, status=DONE)
        return None


class BackupJob:
    """A backup's export or import, or the logs for a bug report, as a child process: its lines, then its end.

    The window shows its last line while it runs and its result when it has ended; like the
    engine, the command line does the same (overpressure backup, support-bundle).
    """

    def __init__(self, codename: str, action: str, path: str, *, name: str = "") -> None:
        """Export CODENAME's backup to PATH, import PATH, check and use the backup PATH, or save its logs to PATH.

        ACTION is export, import, use or logs; NAME exports that backup instead of the way back.
        """
        self.action = action
        command = ["support-bundle"] if action == "logs" else ["backup", action, *(["--name", name] if name else [])]
        self.argv = [sys.executable, "-m", "overpressure", "--device", codename, *command, path]
        self.items: queue.Queue[Item] = queue.Queue()
        self.lines: list[str] = []
        self.code: int | None = None
        self.started = False
        self.begun: float | None = None  # time.monotonic() at its start
        self.fraction: float | None = None  # its last progress line's share; None before the first
        self.progress = ""  # its last progress line's text

    @property
    def running(self) -> bool:
        """Tell whether it has started and not ended."""
        return self.started and self.code is None

    def start(self) -> None:
        """Start the child."""
        self.started, self.begun = True, time.monotonic()
        env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
        proc = subprocess.Popen(  # noqa: S603  # this Python and fixed arguments, no shell
            self.argv,
            cwd=REPO,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

        def read() -> None:
            for line in proc.stdout or ():
                self.items.put(("line", line))
            code = proc.wait()
            if proc.stdout is not None:
                with contextlib.suppress(OSError):
                    proc.stdout.close()
            self.items.put(("exit", code))

        threading.Thread(target=read, daemon=True).start()

    def receive(self) -> bool:
        """Take what has arrived; return whether anything did."""
        changed = False
        for kind, value in drain(self.items):
            changed = True
            found = progress.parse(str(value)) if kind == "line" else None
            if kind == "exit":
                self.code = int(value)
            elif found is not None:
                self.fraction, self.progress = found
            elif str(value).strip():
                self.lines.append(str(value).rstrip())
        return changed

    def status(self, now: float) -> str:
        """Return its status line: how far it is and how long it has run."""
        ran = progress.clock(0 if self.begun is None else now - self.begun)
        return ran if self.fraction is None else f"{self.fraction:.0%} · {ran}"

    def last(self) -> str:
        """Return its last line, or "" before the first."""
        return self.lines[-1] if self.lines else ""

    def error(self) -> str:
        """Return why it failed: its error line, else its last line."""
        found = next((line for line in reversed(self.lines) if line.startswith("error:")), self.last())
        return found.removeprefix("error:").strip()


class DemoBackupJob(BackupJob):
    """--demo's backup job: a few lines over a few seconds, nothing read or written."""

    def __init__(self, codename: str, action: str, path: str, *, name: str = "", pace: float = 1.0) -> None:
        """Pretend to export, import or use PATH; PACE scales its pauses (0 in tests)."""
        super().__init__(codename, action, path, name=name)
        self.pace = pace

    def start(self) -> None:
        """Send the demo's lines on a thread."""
        self.started, self.begun = True, time.monotonic()
        if self.action == "logs":
            lines = ["Collecting the installer's logs and the headset's own", "  about.txt", "  installer/install.log"]
            last = f"Saved to {self.argv[-1]}"
        elif self.action == "use":
            lines = [f"Checking the backup in {self.argv[-1]}", *(f"checked lun{n}/demo.bin" for n in (1, 2, 3))]
            last = f"{self.argv[-1]} is your way back now."
        else:
            verb = "Exporting" if self.action == "export" else "Importing"
            lines = [f"Checking the backup ({self.argv[-1]})"]
            lines += [f"{verb} lun{n}/demo.bin ({n} of 3)" for n in (1, 2, 3)]
            last = f"{'Exported to' if self.action == 'export' else 'Imported:'} {self.argv[-1]}"

        def work() -> None:
            for n, line in enumerate(lines):
                time.sleep(0.4 * self.pace)
                self.items.put(("line", line))
                self.items.put(("line", progress.line(line, (n + 1) / (len(lines) + 1))))
            self.items.put(("line", last))
            self.items.put(("exit", 0))

        threading.Thread(target=work, daemon=True).start()


def drain(items: queue.Queue[Item]) -> Iterator[Item]:
    """Yield what has arrived from an engine without waiting."""
    for _ in range(items.qsize()):  # the window is the only reader: what is counted is there
        yield items.get_nowait()

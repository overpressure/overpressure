# SPDX-License-Identifier: Unlicense
"""Keep this computer awake while a command touches the headset: a sleep mid-write leaves it half written.

Every command that touches the headset holds it from its start to its end (overpressure's command line, so the
window's runs and steps too, which it starts as that command line), not only its writes: a sleep while the
headset builds its system from this computer's downloads breaks the install as well. It keeps the computer from
sleeping when idle; the display may still turn off.

- Windows: SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED) on the thread that runs the command, cleared
  at its end (a process that ends clears it too).
- macOS: caffeinate -i -w PID, which ends with this process however it ends.
- Linux: systemd-inhibit blocking sleep, idle and the lid switch (logind's), around tail --pid=PID, which ends
  with this process; where the lid switch may not be inhibited, sleep and idle alone.

Closing a laptop's lid still sleeps it on Windows and macOS: the owner keeps it open. A computer whose way is
missing (no systemd-inhibit) goes on, and the command says once that it may sleep.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import shutil
import subprocess
import sys
from typing import IO, TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from contextlib import AbstractContextManager

#: Windows' SetThreadExecutionState flags.
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
#: What the lock is called in the system's list of what keeps it awake.
WHO = "overpressure"
WHY = "writing to the headset"
#: What logind's inhibitor blocks: with the lid switch, then without it (polkit may refuse that one).
LINUX_WHAT = ("sleep:idle:handle-lid-switch", "sleep:idle")
#: How long a holder has to refuse before it counts as holding.
SETTLE = 0.5
MAY_SLEEP = "warning: this computer may sleep during the run ({}): keep it awake until the run ends"


def windows_hold(set_state: Callable[[int], int] | None = None) -> Callable[[], object] | None:
    """Hold Windows awake on this thread; return what releases it, or None when Windows refused."""
    call = set_state or ctypes.windll.kernel32.SetThreadExecutionState  # Windows only
    if not call(ES_CONTINUOUS | ES_SYSTEM_REQUIRED):
        return None
    return lambda: call(ES_CONTINUOUS)


def holder_argv(platform: str, pid: int, which: Callable[[str], str | None] = shutil.which) -> list[list[str]]:
    """Return the programs that hold macOS or Linux awake while process @p pid runs, the first to try first."""
    if platform == "darwin":
        caffeinate = which("caffeinate")
        return [[caffeinate, "-i", "-w", str(pid)]] if caffeinate else []
    inhibit, tail = which("systemd-inhibit"), which("tail")
    if not (inhibit and tail):
        return []
    return [
        [
            inhibit,
            f"--what={what}",
            f"--who={WHO}",
            f"--why={WHY}",
            "--mode=block",
            tail,
            f"--pid={pid}",
            "-f",
            "/dev/null",
        ]
        for what in LINUX_WHAT
    ]


def spawn_holder(
    argvs: list[list[str]], popen: Callable[..., subprocess.Popen] = subprocess.Popen
) -> subprocess.Popen | None:
    """Start the first holder that stays: one that ends within SETTLE was refused (its inhibitor, polkit)."""
    for argv in argvs:
        try:
            process = popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            continue
        try:
            process.wait(SETTLE)
        except subprocess.TimeoutExpired:
            return process
    return None


@contextlib.contextmanager
def keep_awake(
    platform: str = sys.platform,
    *,
    out: IO[str] | None = None,
    set_state: Callable[[int], int] | None = None,
    which: Callable[[str], str | None] = shutil.which,
    popen: Callable[..., subprocess.Popen] = subprocess.Popen,
) -> Generator[bool, None, None]:
    """Keep this computer from sleeping until the block ends; yield whether it holds (else a warning was said)."""
    out = out or sys.stderr
    if platform == "win32":
        release = windows_hold(set_state)
        if release is None:
            out.write(MAY_SLEEP.format("Windows refused to keep it awake") + "\n")
        try:
            yield release is not None
        finally:
            if release is not None:
                release()
        return
    holder = spawn_holder(holder_argv(platform, os.getpid(), which), popen)
    if holder is None:
        way = "caffeinate" if platform == "darwin" else "systemd-inhibit"
        out.write(MAY_SLEEP.format(f"no {way} that holds it") + "\n")
    try:
        yield holder is not None
    finally:
        if holder is not None:
            holder.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                holder.wait(5)


#: What the command line holds around a command that touches the headset; the tests' stand-in holds nothing.
HOLD: Callable[[], AbstractContextManager[bool]] = keep_awake

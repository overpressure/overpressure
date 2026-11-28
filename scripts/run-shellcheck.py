#!/usr/bin/env python3
# SPDX-License-Identifier: Unlicense
"""Shellcheck over every tracked shell script, down to its warnings (its style notes are not a verdict).

A script's shell is its first line's (#!/bin/sh as dash, the closest to BusyBox's ash a headset's scripts may run
on), else a `# shellcheck shell=NAME` line near its top; a sourced `.sh` without either is checked as sh.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def shell(data: bytes, *, sourced: bool = False) -> str | None:
    """Return the shell of a script by its first line or a shellcheck directive, or None for anything else.

    @p sourced: a .sh file, which without a shebang is a sourced script, checked as sh.
    """
    first = data.split(b"\n", 1)[0]
    if first.startswith(b"#!"):
        if b"bash" in first:
            return "bash"
        if first.rstrip().endswith((b"/sh", b" sh", b"ash")):
            return "dash"
        return None
    for line in data.split(b"\n")[:10]:
        if line.startswith(b"# shellcheck shell="):
            return line.split(b"=", 1)[1].split()[0].decode()
    return "sh" if sourced else None


def main(argv: list[str]) -> int:
    """Check every tracked shell script (of --repo DIR: a headset's); fail when any has a warning or an error."""
    repo = Path(argv[argv.index("--repo") + 1]).resolve() if "--repo" in argv else REPO
    # In the build container a worktree's repository is at OVERPRESSURE_GIT_DIR (overpressure/linux.py).
    git_dir = os.environ.get("OVERPRESSURE_GIT_DIR") if repo == REPO else None
    where = ["--git-dir", git_dir, "--work-tree", str(repo)] if git_dir else ["-C", str(repo)]
    ls_files = ["git", *where, "ls-files", "-z"]
    names = subprocess.run(ls_files, check=True, stdout=subprocess.PIPE).stdout  # noqa: S603  # git from PATH, no shell
    code = 0
    count = 0
    for name in names.decode().split("\0"):
        path = repo / name
        # .command: a macOS shell script a double-click runs
        if not name or not path.is_file() or path.suffix not in ("", ".sh", ".command"):
            continue
        kind = shell(path.read_bytes()[:1000], sourced=path.suffix == ".sh")
        if not kind:
            continue
        count += 1
        check = ["shellcheck", "--severity=warning", "--shell", kind, str(path)]
        code |= subprocess.call(check)  # noqa: S603  # shellcheck from PATH on a tracked file, no shell
    print(f"{count} scripts checked")
    return 1 if code else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

# SPDX-License-Identifier: Unlicense
"""overpressure's command line: overpressure [--device CODENAME] [--accept-disclaimer] COMMAND [ARGS...].

The app's executable runs it with its bundled Python (overpressure doctor); in a development checkout it is
overpressure.

  --version            this overpressure: its version, channel (stable, beta, preview) and commit
  carry-over [FOLDER]  bring the backup, settings and installer records over from the earlier
                       overpressure folder (the app asks on its first start)

  devices              the headsets in devices/
  headset list | releases CODENAME | add CODENAME [--channel stable|beta|preview | --version V | --branch NAME]
  headset update CODENAME
                       the headsets overpressure knows, their releases, one downloaded into devices/ (a branch:
                       a preview of it), its newer release on the channel it came from
  serve --json [--demo]
                       the engine as a server for the app: requests, answers and the installer's
                       events as JSON lines (overpressure/serve.py)
  steps                the headset's workflow steps and their command lines
  run STEP [NAME=VALUE...]
                       run a step as the app's Advanced mode does, with parameters
  doctor [--development]
                       what this computer must have for the headset, with fixes (--development: every
                       check, the installer's and the builds' too)
  tools [NAME...]      fetch the pinned host tools: platform-tools, edl-ng
  settle               move each headset's backups and private files from the shared backup/ and
                       assets/ into its own folder there (done as overpressure starts, but not in
                       a development checkout)
  container pull|run -- CMD|shell|binfmt
                       the build container, where every Linux-root step (the builds) runs
  ram-boot [IMAGE]     boot an image from RAM with fastboot boot (writes nothing), where the
                       headset's bootloader allows it
  install [--workflow KEY] [--json] [--plan] [--restart STAGE]
                       the installer: the headset's stages in order, resumable (the app's engine)
  upgrade [--json] [--plan] [--restart STAGE]
                       the installer's upgrade: a new system, the headset's data kept
  restore [--json] [--plan] [--restart STAGE]
                       the installer's way back to the headset's own system, from its backup
  backup export FILE | backup import FILE | backup compact
                       the headset's backup into one checked file, or from one onto this computer
  support-bundle FILE  the installer's logs and the headset's own in one zip for a bug report,
                       this computer's identifiers masked (the app's Save logs)
  COMMAND [ARGS...]    a command of the headset (listed below once a headset is known)

The headset is --device, else OVERPRESSURE_DEVICE (environment or .env), else the only one in
devices/. "overpressure COMMAND --help" shows a command's options.

A command that touches the headset (the installer, ram-boot, a headset command such as dev install;
not the builds) first shows the disclaimer and asks y or n; --accept-disclaimer accepts it without
asking, for unattended runs (overpressure/disclaimer.py). It also refuses to start on a computer
that runs on its battery below 30 %.

overpressure refuses to run with administrator rights (Run as administrator, sudo, root), except
inside the build container and on GitHub Actions (overpressure/elevated.py).
"""

from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from . import (
    awake,
    backup,
    carryover,
    catalogue,
    disclaimer,
    doctor,
    elevated,
    fastboot,
    install,
    linux,
    localconfig,
    runner,
    support,
    tools,
    update,
    version,
)
from .headset import Headset, Registry, discover, settle

if TYPE_CHECKING:
    from collections.abc import Callable


def select(registry: Registry, codename: str | None) -> Headset | None:
    """Return the headset to work on, or None when the choice is open."""
    if codename is None:
        codename = os.environ.get("OVERPRESSURE_DEVICE") or None
    if codename is None:
        env = localconfig.ROOT / ".env"
        values = localconfig.parse(env.read_text(encoding="utf-8")) if env.exists() else {}
        codename = values.get("OVERPRESSURE_DEVICE") or None
    if codename:
        return registry.get(codename)
    if len(registry.headsets) == 1:
        return next(iter(registry.headsets.values()))
    return None


def usage(headset: Headset | None) -> str:
    """Return the usage text, with the headset's own commands when one is chosen."""
    text = __doc__.strip()
    if headset is not None:
        lines = [f"\nCommands of the {headset.info.name} ({headset.info.codename}):"]
        lines += [f"  {word:<20} {cmd.help}" for word, cmd in headset.commands().items()]
        text += "\n" + "\n".join(lines)
    return text


def ram_boot(headset: Headset, argv: list[str]) -> int:
    """Boot an image from RAM: ram-boot [IMAGE]."""
    target = headset.ram_boot()
    if target is None:
        print(f"error: the {headset.info.name} has no RAM boot in overpressure", file=sys.stderr)
        return 2
    if argv[:1] in (["-h"], ["--help"]):
        print("usage: overpressure ram-boot [IMAGE]")
        print(f"default image: {target.image()}")
        return 0
    try:
        fastboot.ram_boot(target, Path(argv[0]) if argv else None)
    except fastboot.Refused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 3
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def _devices(registry: Registry, _headset: Headset | None, _args: list[str]) -> int:
    for name, h in sorted(registry.headsets.items()):
        print(f"{name:<12} {h.info.name}" + (f" ({h.info.soc})" if h.info.soc else ""))
    for name, why in sorted(registry.refused.items()):
        print(f"{name:<12} refused: {why}")
    if not registry.headsets and not registry.refused:
        print("no headsets in devices/: overpressure headset list, then headset add CODENAME")
    return 0


def _headset_files() -> list[Path]:
    """Return the files each headset's way back needs (its backup set), once the headsets are in devices/."""
    found: list[Path] = []
    for headset in discover().headsets.values():
        try:
            bundle = headset.backup_set()
        except (OSError, ValueError, KeyError):
            continue  # no backup named yet
        if bundle is not None:
            found += [bundle.identity, *bundle.files.values()]
    return found


def _carry_over(_registry: Registry, _headset: Headset | None, args: list[str]) -> int:
    old = Path(args[0]) if args else carryover.previous()
    if old is None:
        print("no earlier overpressure folder beside this one to bring the backup and settings from")
        return 1
    try:
        brought = carryover.carry(old, headset_files=_headset_files)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"From {old}: " + (", ".join(brought) if brought else "nothing this folder lacks"))
    return 0


def _headset_command(_registry: Registry, _headset: Headset | None, args: list[str]) -> int:
    return catalogue.main(args)


def _serve(registry: Registry, _headset: Headset | None, args: list[str]) -> int:
    from . import serve  # noqa: PLC0415  # only the app needs it

    return serve.main(args, registry)


def _container(_registry: Registry, _headset: Headset | None, args: list[str]) -> int:
    return linux.main(args)


def _tools(_registry: Registry, _headset: Headset | None, args: list[str]) -> int:
    return tools.main(args)


def _settle(registry: Registry, _headset: Headset | None, _args: list[str]) -> int:
    settle(registry, checkout=True)
    print("Each headset's files are in its own folders.")
    return 0


def _doctor(_registry: Registry, headset: Headset | None, args: list[str]) -> int:
    # The owner's view by default: what this computer must have. --development: every check, the build
    # container's too (they start it).
    development = "--development" in args
    checks = doctor.run(headset, builds=development)
    shown = checks if development else doctor.owners(checks)
    print(doctor.report(shown, hidden=len(checks) - len(shown)))
    return 1 if doctor.failed(shown) else 0


def _steps(headset: Headset, _args: list[str]) -> int:
    for step in headset.steps():
        argv = runner.process(headset, step, {})
        print(f"{step.group:<8} {step.key:<20} {step.title}\n{'':<30}{runner.display(argv)}")
    return 0


def _run(headset: Headset, args: list[str]) -> int:
    steps = {s.key: s for s in headset.steps()}
    if not args or args[0] not in steps:
        print("usage: run STEP [NAME=VALUE...]; steps: " + ", ".join(steps), file=sys.stderr)
        return 2
    values = dict(item.split("=", 1) for item in args[1:] if "=" in item)
    command = runner.process(headset, steps[args[0]], values)
    print("$ " + runner.display(command), flush=True)
    return runner.run(command, print)


#: The commands of overpressure itself, with or without a headset.
GENERIC: dict[str, Callable[[Registry, Headset | None, list[str]], int]] = {
    "--version": lambda _registry, _headset, _rest: print(version.describe()) or 0,
    "carry-over": _carry_over,
    "devices": _devices,
    "headset": _headset_command,
    "serve": _serve,
    "container": _container,
    "tools": _tools,
    "doctor": _doctor,
    "settle": _settle,
}
#: overpressure's commands that work on the chosen headset.
ON_HEADSET: dict[str, Callable[[Headset, list[str]], int]] = {
    "steps": _steps,
    "ram-boot": ram_boot,
    "run": _run,
    "install": install.main,
    "upgrade": install.upgrade,
    "restore": install.restore,
    "backup": backup.main,
    "support-bundle": support.main,
    "update": update.main,
}


#: overpressure's own commands that touch the headset; --plan and --help run nothing.
TOUCHING = ("ram-boot", "install", "upgrade", "restore")


def touches(headset: Headset, argv: list[str]) -> bool:
    """Tell whether ARGV (its command word first) touches the headset: the disclaimer and the power check first."""
    word, rest = argv[0], argv[1:]
    if any(a in ("-h", "--help", "--plan") for a in rest):
        return False
    if word == "ram-boot":
        return headset.ram_boot() is not None  # else it only says the headset has none
    if word in TOUCHING:
        return True
    if word == "run":
        steps = {s.key: s for s in headset.steps()}
        step = steps.get(rest[0]) if rest else None
        return step is not None and not step.script and bool(step.argv) and headset.touches(list(step.argv))
    return word not in ON_HEADSET and headset.touches(argv)


def _dispatch(registry: Registry, headset: Headset | None, argv: list[str]) -> int:
    word = argv[0]
    if word in GENERIC:
        return GENERIC[word](registry, headset, argv[1:])
    if headset is None:
        print("error: choose a headset with --device (overpressure devices)", file=sys.stderr)
        return 2
    if word not in ON_HEADSET and word not in headset.commands():
        print(usage(headset))
        return 2
    if not touches(headset, argv):
        return _command(headset, argv)
    refused = disclaimer.gate()
    if refused:
        return refused
    # Awake to its end: a computer that sleeps mid-write leaves the headset half written (overpressure.awake).
    with awake.HOLD():
        return _command(headset, argv)


def _command(headset: Headset, argv: list[str]) -> int:
    if argv[0] in ON_HEADSET:
        return ON_HEADSET[argv[0]](headset, argv[1:])
    return headset.main(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the command line; as the program (no @p argv), its output in UTF-8 (utf8_output).

    The overpressure command a checkout's environment installs (uv run overpressure) calls this directly, past
    python -m overpressure's own setup below.
    """
    if argv is None:
        utf8_output()
    argv = list(sys.argv[1:] if argv is None else argv)
    if elevated.elevated():
        text = elevated.message()
        print(f"error: {text}", file=sys.stderr)
        return elevated.REFUSED
    if disclaimer.FLAG in argv:  # anywhere: no command has an option of that name
        argv.remove(disclaimer.FLAG)
        disclaimer.accept()
    with contextlib.suppress(OSError):  # an earlier overpressure's .env: its records move out, once
        localconfig.retire()
    codename = None
    if argv[:1] == ["--device"] and len(argv) > 1:
        codename, argv = argv[1], argv[2:]
    elif argv and argv[0].startswith("--device="):
        codename, argv = argv[0].split("=", 1)[1], argv[1:]
    registry = discover()
    settle(registry)  # a headset's files from an earlier layout move, once, before anything reads them
    try:
        headset = select(registry, codename)
    except KeyError as exc:
        if not argv or argv[0] not in GENERIC:  # overpressure's own commands work without it (headset add)
            print(f"error: {exc.args[0]}", file=sys.stderr)
            return 2
        headset = None
    if not argv or argv[0] in ("-h", "--help"):
        print(usage(headset))
        return 0 if argv else 2
    return _dispatch(registry, headset, argv)


def utf8_output(*streams: object) -> None:
    """Write @p streams (standard output and error by default) as UTF-8 on every host.

    Redirected to a file or a pipe, Python on Windows writes the system's code page (cp1252), which
    has no character for much of what the tools pass on (a build's arrows, PICO OS's names): print
    would raise mid-command. A stream without reconfigure (none at all under pythonw, a test's
    StringIO) is left as it is.
    """
    for stream in streams or (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    sys.exit(main())

# SPDX-License-Identifier: Unlicense
"""overpressure's command line: python -m overpressure [--device CODENAME] [--accept-disclaimer] COMMAND [ARGS...].

  --version            this overpressure: its version, channel (stable, beta, preview) and commit
  carry-over [FOLDER]  bring the backup, settings and installer records over from the earlier
                       overpressure folder beside this one (the window asks on its first start)

  devices              the headsets in devices/
  headset list | releases CODENAME | add CODENAME [--channel stable|beta|preview | --version V | --branch NAME]
  headset update CODENAME
                       the headsets overpressure knows, their releases, one downloaded into devices/ (a branch:
                       a preview of it), its newer release on the channel it came from
  gui [--advanced] [--demo | --demo-fresh] [--demo-headsets]
                       the window: the installer, and every step of the headset in its Advanced mode;
                       it opens on the page that asks which headset, unless --device names one
  serve --json [--demo]
                       the engine as a server for the app: requests, answers and the installer's
                       events as JSON lines (overpressure/serve.py)
  steps                the headset's workflow steps and their command lines
  run STEP [NAME=VALUE...]
                       run a step as the window does, with parameters
  doctor               what this host has and lacks for the headset's workflow, with fixes
  tools [NAME...]      fetch the pinned host tools: platform-tools, edl-ng
  settle               move each headset's backups and private files from the shared backup/ and
                       assets/ into its own folder there (done as overpressure starts, but not in
                       a development checkout)
  container pull|run -- CMD|shell|binfmt
                       the build container, where every Linux-root step (the builds) runs
  ram-boot [IMAGE]     boot an image from RAM with fastboot boot (writes nothing), where the
                       headset's bootloader allows it
  install [--workflow KEY] [--json] [--plan] [--restart STAGE]
                       the installer: the headset's stages in order, resumable (the window's engine)
  upgrade [--json] [--plan] [--restart STAGE]
                       the installer's upgrade: a new system, the headset's data kept
  restore [--json] [--plan] [--restart STAGE]
                       the installer's way back to the headset's own system, from its backup
  backup export FILE | backup import FILE | backup compact
                       the headset's backup into one checked file, or from one onto this computer
  support-bundle FILE  the installer's logs and the headset's own in one zip for a bug report,
                       this computer's identifiers masked (the window's Save logs...)
  COMMAND [ARGS...]    a command of the headset (listed below once a headset is known)

The headset is --device, else OVERPRESSURE_DEVICE (environment or .env), else the only one in
devices/; the window asks instead, unless --device names one. "python -m overpressure COMMAND
--help" shows a command's options.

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
from typing import Callable

from . import (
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
    version,
)
from .headset import Headset, Registry, discover, settle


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
        print("usage: python -m overpressure ram-boot [IMAGE]")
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
        print("no headsets in devices/: python -m overpressure headset list, then headset add CODENAME")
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


def offer_carry_over() -> bool:
    """Ask in a small window, before the main one, whether to bring an earlier folder's data over.

    Return whether anything came (the headsets in devices/ are then looked for again).
    """
    old = carryover.previous()
    if old is None:
        return False
    import tkinter as tk  # noqa: PLC0415  # only for this question
    from tkinter import messagebox  # noqa: PLC0415  # only for this question

    root = tk.Tk()
    root.withdraw()
    brought: list[str] = []
    try:
        if messagebox.askyesno("overpressure: your earlier folder", carryover.question(old), parent=root):
            brought = carryover.carry(old, headset_files=_headset_files)
            messagebox.showinfo("overpressure", "Brought over: " + (", ".join(brought) or "nothing"), parent=root)
        else:
            carryover.decline(old)
    except (OSError, ValueError) as exc:
        messagebox.showerror("overpressure", f"Could not bring everything over: {exc}", parent=root)
    finally:
        root.destroy()
    return bool(brought)


def _headset_command(_registry: Registry, _headset: Headset | None, args: list[str]) -> int:
    return catalogue.main(args)


GUI_USAGE = """usage: python -m overpressure gui [--advanced] [--demo | --demo-fresh] [--demo-headsets]

  (nothing)       the installer: its stages, one main button each
  --advanced      open Advanced mode first: every step of the headset, one click each
  --demo          a fake installer engine, a fake step program and fixed checks: no headset, nothing runs;
                  its installer starts as if an earlier run had done four stages (the start page)
  --demo-fresh    the same, with nothing done before
  --demo-headsets the demo (--demo unless --demo-fresh) with a fake second headset, which has no installer

The window opens on "Which headset do you have?", also with one headset in devices/; only --device skips
it (OVERPRESSURE_DEVICE does not). The headset chosen last is marked there and kept in out/window.json,
not in .env; the demo keeps it in the window only. The header's Headsets link comes back to it. The window
needs CustomTkinter (the gui extra); the command line does everything it does."""
GUI_FLAGS = ("--advanced", "--demo", "--demo-fresh", "--demo-headsets")


def _gui(registry: Registry, headset: Headset | None, args: list[str]) -> int:
    if args[:1] in (["-h"], ["--help"]):
        print(GUI_USAGE)
        return 0
    if any(a not in GUI_FLAGS for a in args):
        print(GUI_USAGE, file=sys.stderr)
        return 2
    from . import window  # noqa: PLC0415  # only the window needs it

    missing = window.available()
    if missing:
        print(f"error: the window needs CustomTkinter and Tk ({missing}): {window.HOW}.", file=sys.stderr)
        return 1
    fresh = "--demo-fresh" in args
    demo = fresh or "--demo" in args or "--demo-headsets" in args
    if not demo and offer_carry_over():
        registry = discover()  # the headsets it brought into devices/
    return window.main(registry, headset, demo=demo, fresh=fresh, advanced="--advanced" in args)


def demo_headsets(registry: Registry) -> Registry:
    """Return REGISTRY with gui --demo-headsets' fake second headset, which exists in that demo only."""
    from .window.headsets import DemoHeadset  # noqa: PLC0415  # the window's package, only for the demo

    fake = DemoHeadset()
    return Registry({**registry.headsets, fake.info.codename: fake})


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


def _doctor(_registry: Registry, headset: Headset | None, _args: list[str]) -> int:
    checks = doctor.run(headset)
    print(doctor.report(checks))
    return 1 if doctor.failed(checks) else 0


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
    "gui": _gui,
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
        print("error: choose a headset with --device (python -m overpressure devices)", file=sys.stderr)
        return 2
    if word not in ON_HEADSET and word not in headset.commands():
        print(usage(headset))
        return 2
    if touches(headset, argv):
        refused = disclaimer.gate()
        if refused:
            return refused
    if word in ON_HEADSET:
        return ON_HEADSET[word](headset, argv[1:])
    return headset.main(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the command line."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if elevated.elevated():
        text = elevated.message()
        print(f"error: {text}", file=sys.stderr)
        if "gui" in argv:  # the window may have been started without a terminal
            elevated.show(text)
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
    if argv[:1] == ["gui"] and "--demo-headsets" in argv:
        registry = demo_headsets(registry)  # before the choice, so the window can ask
    try:
        # The window asks which headset on its first page: only --device skips it, not .env's choice.
        headset = None if argv[:1] == ["gui"] and codename is None else select(registry, codename)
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


def gui() -> int:
    """Open the window: the overpressure-gui launcher."""
    utf8_output()
    return main(["gui"])


if __name__ == "__main__":
    utf8_output()
    sys.exit(main())

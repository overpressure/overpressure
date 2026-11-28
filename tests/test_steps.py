# SPDX-License-Identifier: Unlicense
"""overpressure.steps: Advanced mode's steps and their command lines, container paths, a step's program."""

from __future__ import annotations

import queue
import sys
import unittest
from typing import TYPE_CHECKING

from overpressure import REPO, runner
from overpressure import steps as advanced
from overpressure.headset import Command, Headset, Info, Param, Registry, Step
from overpressure.install import Stage, Task

if TYPE_CHECKING:
    from overpressure.engines import Item


class Fake(Headset):
    info = Info("fake", "Fake headset", "SoC", "a summary")

    def commands(self):
        return {"build": Command("image", "builds", keep=True), "flash": Command("flash", "flashes")}

    def steps(self):
        return (
            Step(
                "img",
                "Image",
                "Image",
                ("build", "--firmware", "{firmware}", "{fast}"),
                "Builds the image.",
                params=(Param("firmware", "Firmware", "a"), Param("fast", "Fast", "0", "flag", option="--fast")),
            ),
            Step(
                "us",
                "Userspace",
                "Image",
                ("scripts/build.sh", "{root}", "assets/fw-{version}", "{out}"),
                params=(
                    Param("root", "Root", "/var/tmp/b", "path"),  # noqa: S108  # a default word, nothing is written
                    Param("version", "Version", "1.2"),
                    Param("out", "Out", ""),
                ),
                script=True,
                linux_root=True,
            ),
            Step(
                "fl",
                "Flash",
                "Headset",
                ("flash", "{image}", "{folder}"),
                "Writes the image.",
                params=(Param("image", "Image", "out/x.img", "path"), Param("folder", "Folder", "out/dev", "path")),
                writes=True,
            ),
        )

    def install_plan(self):
        return (Stage("s", "Stage", "", (Task("t", "Task", lambda _ctx: None),)),)


class Other(Headset):
    info = Info("other", "Other headset")

    def commands(self):
        return {}

    def steps(self):
        return (Step("tools", "Tools", "Setup", ("tools",)),)


class FakeProcess:
    """A step's program that runs nothing: the test puts its lines and its exit."""

    def __init__(self) -> None:
        self.items: queue.Queue[Item] = queue.Queue()
        self.argv: list[str] | None = None
        self.stops = 0

    def start(self, argv: list[str]) -> None:
        self.argv = argv

    def stop(self) -> None:
        self.stops += 1


class StepsTests(unittest.TestCase):
    def test_the_checks_come_first_and_the_steps_follow_their_groups(self):
        steps = advanced.Steps(Registry({"fake": Fake()}))
        groups = [(g, [e.key for e in entries]) for g, entries in steps.groups()]
        self.assertEqual(groups, [("Setup", ["doctor"]), ("Image", ["img", "us"]), ("Headset", ["fl"])])
        self.assertEqual(steps.selected, advanced.DOCTOR)
        self.assertIsNone(steps.step())
        self.assertEqual((steps.command(), steps.about()), ("", "SoC · a summary"))

    def test_the_command_line_follows_the_parameters(self):
        h = Fake()
        steps = advanced.Steps(Registry({"fake": h}))
        self.assertTrue(steps.select("img"))
        self.assertIn("--device fake build --firmware a", steps.command())
        steps.set_value("fast", "1")
        steps.set_value("firmware", "b")
        self.assertEqual(steps.argv(), runner.process(h, h.steps()[0], {"firmware": "b", "fast": "1"}))
        self.assertTrue(steps.command().endswith("build --firmware b --fast"))
        self.assertEqual(steps.command(), runner.display(steps.argv()))

    def test_values_are_kept_per_headset_and_step(self):
        steps = advanced.Steps(Registry({"fake": Fake(), "other": Other()}))
        steps.select("img")
        steps.set_value("firmware", "b")
        steps.choose("other")
        self.assertEqual(steps.selected, advanced.DOCTOR)  # it has no img
        self.assertFalse(steps.select("img"))
        self.assertTrue(steps.select("tools"))
        steps.choose("fake")
        steps.select("img")
        self.assertIn("--firmware b", steps.command())

    def test_help_says_where_it_runs_and_that_it_writes(self):
        steps = advanced.Steps(Registry({"fake": Fake()}))
        _, us, fl = Fake().steps()
        self.assertEqual(steps.help(fl), "Writes the image. Writes to the headset: asks before it starts.")
        self.assertEqual(steps.help(us), "Runs on Linux as root, in the build container.")

    def test_browse_picks_files_and_folders_on_this_host_only(self):
        _, us, fl = Fake().steps()
        self.assertEqual([advanced.browse(fl, p) for p in fl.params], ["file", "folder"])
        self.assertEqual(advanced.browse(us, us.params[0]), "")  # in the container's /var/tmp volume
        inside = Param("out", "Out", "out/userspace", "path")
        self.assertEqual(advanced.browse(us, inside), "folder")  # in the repository: the container sees it
        self.assertEqual(advanced.browse(us, us.params[1]), "")  # not a path
        self.assertEqual(advanced.relative(str(REPO / "out" / "x.img")), "out/x.img")
        outside = str(REPO.parent / "elsewhere.img")
        self.assertEqual(advanced.relative(outside), outside)


class ContainerPathTests(unittest.TestCase):
    STEP = Step(
        "b",
        "Build",
        "Image",
        ("scripts/build.sh", "{root}", "{out}"),
        params=(Param("root", "Build folder", "/var/tmp/b", "path"), Param("out", "Output", "out/b", "path")),  # noqa: S108  # a default word, nothing is written
        script=True,
        linux_root=True,
    )

    def test_the_container_sees_the_repository_and_var_tmp_only(self):
        self.assertEqual(advanced.container_path("/var/tmp/pico4-build"), "/var/tmp/pico4-build")  # noqa: S108  # a path word
        self.assertEqual(advanced.container_path("/work/out"), "/work/out")
        self.assertEqual(advanced.container_path("out/userspace"), "out/userspace")
        self.assertEqual(advanced.container_path(str(REPO / "out" / "x")), "out/x")
        self.assertIsNone(advanced.container_path(str(REPO.parent / "elsewhere")))
        self.assertIsNone(advanced.container_path("../elsewhere"))
        self.assertIsNone(advanced.container_path("/etc/passwd"))
        self.assertIsNone(advanced.container_path("/var/tmpfoo"))  # noqa: S108  # a path word

    def test_a_path_outside_is_refused_before_the_run_and_one_inside_made_relative(self):
        class One(Fake):
            def steps(self) -> tuple[Step, ...]:
                return (ContainerPathTests.STEP,)

        model = advanced.Steps(Registry({"fake": One()}))
        model.select("b")
        self.assertEqual(model.problem(), "")
        model.set_value("out", str(REPO / "out" / "elsewhere"))
        self.assertIn("out/elsewhere", model.argv())  # relative, as the container sees it
        self.assertEqual(model.problem(), "")
        model.set_value("out", str(REPO.parent / "outside"))
        self.assertIn("The build container sees only the repository and /var/tmp", model.problem())
        model.set_value("out", "out/b")
        model.set_value("root", "/srv/build")
        self.assertTrue(model.problem())


class ProcessTests(unittest.TestCase):
    def items(self, process: advanced.StepProcess | advanced.DemoProcess) -> list[Item]:
        found = []
        while True:
            item = process.items.get(timeout=30)
            found.append(item)
            if item[0] == "exit":
                return found

    def test_a_steps_program_streams_its_lines_and_its_exit_status(self):
        process = advanced.StepProcess()
        process.start([sys.executable, "-c", "print('a'); print('b'); raise SystemExit(3)"])
        self.assertEqual(self.items(process), [("line", "a"), ("line", "b"), ("exit", 3)])

    def test_stop_ends_the_program(self):
        process = advanced.StepProcess()
        process.start([sys.executable, "-c", "import time; print('up', flush=True); time.sleep(60)"])
        self.assertEqual(process.items.get(timeout=30), ("line", "up"))
        process.stop()
        kind, code = process.items.get(timeout=30)
        self.assertEqual(kind, "exit")
        self.assertNotEqual(code, 0)

    def test_a_program_that_cannot_start_fails(self):
        process = advanced.StepProcess()
        process.start(["overpressure-no-such-program"])
        found = self.items(process)
        self.assertTrue(found[0][1].startswith("error: "))  # ty: ignore[unresolved-attribute]  # a line
        self.assertEqual(found[-1], ("exit", -1))

    def test_the_demo_runs_nothing(self):
        demo = advanced.DemoProcess(pace=0)
        demo.start(["python", "-m", "overpressure", "tools"])
        found = self.items(demo)
        self.assertEqual((len(found), found[-1]), (advanced.DemoProcess.LINES + 1, ("exit", 0)))
        self.assertIn("nothing runs", str(found[0][1]))
        demo = advanced.DemoProcess(pace=40)
        demo.start(["tools"])
        demo.stop()
        self.assertEqual(self.items(demo), [("exit", 1)])


if __name__ == "__main__":
    unittest.main()

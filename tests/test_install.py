# SPDX-License-Identifier: Unlicense
"""overpressure.install: the engine's events, state, resume, done checks, asks, secrets, lock and modes."""

from __future__ import annotations

import contextlib
import functools
import io
import json
import os
import sys
import tempfile
import time
import unittest
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn
from unittest import mock

from overpressure import install, localconfig
from overpressure.headset import Command, Headset, Info, Registry, Workflow
from overpressure.install import IMPORT_BACKUP, Ask, Context, Engine, Failed, Field, NoBackup, Stage, Task
from overpressure.process import until

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

SECRET = "hunter2-very-secret"  # noqa: S105  # a made-up secret the tests look for
INFO = Info("fake", "Fake headset")


@dataclass
class Example(localconfig.Settings):
    PREFIX = "EXAMPLE_"

    serial: str = ""


class FakeClock:
    """A clock whose sleeps pass at once; it keeps each sleep's length."""

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


class Recorder:
    """A UI that records events and answers asks from a script."""

    def __init__(self, answers: dict[str, dict] | None = None):
        self.events: list[dict] = []
        self.answers = answers or {}
        self.stop: Callable[[], None] | None = None

    def start(self, stop: Callable[[], None]) -> None:
        self.stop = stop

    def emit(self, event: dict) -> None:
        self.events.append(event)

    def answer(self, ask: Ask) -> dict | None:
        return self.answers.get(ask.id)

    def kinds(self):
        return [e["event"] for e in self.events]

    def statuses(self):
        return [(e["task"], e["status"]) for e in self.events if e["event"] == "task"]

    def finished(self):
        return next(e for e in self.events if e["event"] == "finished")


class EngineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "out" / "install"
        self.folder = self.out / INFO.codename  # the headset's state and logs
        self.env = self.root / ".env"
        self.ran: list[str] = []
        self.spawned: list[tuple[list[str], bytes | None, bool]] = []
        self.output = {"there": False}

    def spawn(self, argv: list[str], stdin: bytes | None, writes: bool, line: Callable[[str], None]) -> int:  # noqa: FBT001  # the Spawn signature
        self.spawned.append((argv, stdin, writes))
        for text in ("first line", "error: it broke" if "fail" in argv else "last line"):
            line(text)
        return 1 if "fail" in argv else 0

    def capture(self, argv: list[str], _timeout: float) -> tuple[int, str]:
        return 0, "captured " + " ".join(argv)

    def engine(self, stages: Sequence[Stage], ui: Recorder) -> Engine:
        return Engine(INFO, stages, ui, root=self.out, env=self.env, spawn=self.spawn, capture=self.capture)

    def task(self, name: str, **kwargs: object) -> Task:
        def run(ctx: Context) -> None:
            self.ran.append(name)
            ctx.log(f"{name} works")
            ctx.progress(0.5, "half")

        return Task(name, name.title(), kwargs.pop("run", run), **kwargs)  # ty: ignore[invalid-argument-type]  # the tests pass Task fields by name

    def plan(self, **kwargs: object) -> tuple[Stage, ...]:
        return (
            Stage(
                "a", "Stage A", "the first", (self.task("one"), self.task("two", done=lambda _c: self.output["there"]))
            ),
            Stage("b", "Stage B", "the second", (self.task("three", **kwargs),)),
        )

    def test_events_in_order_and_the_state_file(self):
        ui = Recorder()
        self.assertEqual(self.engine(self.plan(), ui).run(), "done")
        self.assertEqual(ui.kinds()[0], "plan")
        self.assertEqual(ui.events[0]["headset"], {"codename": "fake", "name": "Fake headset"})
        self.assertEqual(
            ui.events[0]["stages"][0]["tasks"][0],
            {"id": "one", "title": "One", "estimate": "", "seconds": None, "writes": False, "parts": []},
        )
        self.assertEqual(
            ui.statuses(),
            [
                ("one", "running"),
                ("one", "done"),
                ("two", "running"),
                ("two", "done"),
                ("three", "running"),
                ("three", "done"),
            ],
        )
        self.assertEqual(ui.kinds()[1:5], ["task", "log", "progress", "task"])
        self.assertEqual(ui.events[3], {"event": "progress", "task": "one", "fraction": 0.5, "text": "half"})
        self.assertEqual(ui.events[-1], {"event": "finished", "status": "done", "task": None, "error": "", "where": ""})
        state = json.loads((self.folder / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["schema"], 1)
        self.assertEqual(
            {k: v["status"] for k, v in state["tasks"].items()}, dict.fromkeys(("one", "two", "three"), "done")
        )
        self.assertTrue(all("finished" in v for v in state["tasks"].values()))
        self.assertIn("one works", (self.folder / "one.log").read_text(encoding="utf-8"))

    def test_a_done_task_is_skipped_on_the_next_run_unless_its_check_says_otherwise(self):
        self.engine(self.plan(), Recorder()).run()
        self.ran.clear()
        ui = Recorder()
        self.engine(self.plan(), ui).run()
        self.assertEqual(self.ran, ["two"])  # done before, but its check says its output is gone
        self.assertEqual(ui.statuses()[0], ("one", "done"))

    def test_a_done_check_skips_a_task_on_its_first_run(self):
        self.output["there"] = True
        ui = Recorder()
        self.engine(self.plan(), ui).run()
        self.assertEqual(self.ran, ["one", "three"])
        self.assertIn(("two", "skipped"), ui.statuses())
        self.assertEqual(json.loads((self.folder / "state.json").read_text())["tasks"]["two"]["status"], "skipped")

    def test_a_done_check_that_raises_means_run(self):
        def broken(_ctx: Context) -> NoReturn:
            raise OSError

        stages = (Stage("a", "A", "", (self.task("one", done=broken),)),)
        self.engine(stages, Recorder()).run()
        self.assertEqual(self.ran, ["one"])

    def test_the_first_failure_stops_the_run_and_says_where(self):
        def fail(_ctx: Context) -> None:
            msg = "the cable is out"
            raise Failed(msg, "Plug it in again.")

        stages = (
            Stage("a", "A", "", (self.task("one"), self.task("two", run=fail, where="ignored"))),
            Stage("b", "B", "", (self.task("three"),)),
        )
        ui = Recorder()
        self.assertEqual(self.engine(stages, ui).run(), "failed")
        self.assertEqual(self.ran, ["one"])
        self.assertEqual(
            ui.finished(),
            {
                "event": "finished",
                "status": "failed",
                "task": "two",
                "error": "the cable is out",
                "where": "Plug it in again.",
            },
        )
        self.assertEqual(json.loads((self.folder / "state.json").read_text())["tasks"]["two"]["status"], "failed")

    def test_progress_another_release_made_starts_over_and_the_answers_stay(self):
        def remember(ctx: Context) -> None:
            self.ran.append("remember")
            ctx.remember("skip")
            ctx.remember("steamos", key="flavour")  # a second choice of the same task, under its own key

        def at(release: str) -> Engine:
            stages = (Stage("a", "A", "", (Task("one", "One", remember),)),)
            return Engine(INFO, stages, Recorder(), root=self.out, env=self.env, release=release)

        at("v1.0 aaaa").run()
        at("v1.0 aaaa").run()  # the same release: done, skipped
        self.assertEqual(self.ran, ["remember"])
        state = json.loads((self.out / "fake" / "state.json").read_text())
        self.assertEqual((state["release"], state["choices"]), ("v1.0 aaaa", {"one": "skip", "flavour": "steamos"}))
        at("v1.1 bbbb").run()  # another release: the plan runs again, the answer is still there
        self.assertEqual(self.ran, ["remember", "remember"])
        state = json.loads((self.out / "fake" / "state.json").read_text())
        self.assertEqual((state["release"], state["choices"]), ("v1.1 bbbb", {"one": "skip", "flavour": "steamos"}))

    def test_a_look_goes_on_only_with_the_run_that_stopped_after_it(self):
        # What a run recorded after a look stands for the next run only when that run stopped after the look: not
        # after a finish, another release's progress or a start over (the restore's stale route, 6 December 2026).
        seen: list[bool] = []
        stop = {"write": True}

        def look(ctx: Context) -> None:
            seen.append(ctx.stopped_after())
            if not seen[-1]:
                ctx.forget_after()

        def write(ctx: Context) -> None:
            ctx.remember("route")
            if stop["write"]:
                raise install.Stopped

        def at(release: str, restart: str | None = None) -> str:
            stages = (
                Stage("a", "A", "", (Task("look", "Look", look, done=lambda _c: False), Task("write", "Write", write))),
            )
            return Engine(INFO, stages, Recorder(), root=self.out, env=self.env, release=release).run(restart)

        def choices() -> dict:
            return json.loads((self.out / "fake" / "state.json").read_text()).get("choices", {})

        self.assertEqual(at("v1 aaaa"), "stopped")
        self.assertEqual(at("v1 aaaa"), "stopped")  # stopped in write, after the look: it goes on
        self.assertEqual(at("v1 aaaa", restart="a"), "stopped")  # started over: nothing to go on with
        self.assertEqual(at("v2 bbbb"), "stopped")  # another release's progress
        self.assertEqual(seen, [False, True, False, False])
        stop["write"] = False
        self.assertEqual(at("v2 bbbb"), "done")
        self.assertEqual(choices(), {"write": "route"})
        seen.clear()
        self.assertEqual(at("v2 bbbb"), "done")  # after a finished run the look forgets what came after it
        self.assertEqual((seen, choices()), ([False], {"write": "route"}))  # write ran again and recorded anew

    def test_the_first_write_drops_the_other_workflows_progress_and_keeps_their_answers(self):
        other = self.out / "fake" / "restore" / "state.json"
        other.parent.mkdir(parents=True)
        kept = {"schema": 1, "choices": {"consent": "yes"}, "completed": {"release": "v1", "at": "2026"}}
        other.write_text(json.dumps({**kept, "tasks": {"system": {"status": "done"}}, "last": {"status": "stopped"}}))

        def stop(_ctx: Context) -> None:
            raise install.Stopped

        def run(*tasks: Task) -> None:  # stopped at its end: a finished run forgets the others' state whole
            stages = (Stage("a", "A", "", (*tasks, Task("stop", "Stop", stop))),)
            Engine(INFO, stages, Recorder(), root=self.out, env=self.env, others=("restore",)).run()

        run(self.task("look"))  # nothing written: the restore's progress stays
        self.assertIn("system", json.loads(other.read_text())["tasks"])
        run(self.task("look"), self.task("flash", writes=True))
        self.assertEqual(json.loads(other.read_text()), {**kept, "tasks": {}})

    def test_a_missing_backup_fails_in_the_core_s_words_and_offers_its_import(self):
        def no_backup(_ctx: Context) -> None:
            raise NoBackup(Path("backup/stock"), "the way back needs it", "Nothing was written.")

        ui = Recorder()
        self.engine((Stage("a", "A", "", (self.task("one", run=no_backup),)),), ui).run()
        finished = ui.finished()
        self.assertEqual((finished["offer"], finished["where"]), (IMPORT_BACKUP, "Nothing was written."))
        self.assertIn("overpressure backup import FILE", finished["error"])

    def test_any_exception_fails_in_words_and_the_task_runs_again_next_time(self):
        calls = []

        def flaky(_ctx: Context) -> None:
            calls.append(1)
            if len(calls) == 1:
                msg = "no answer"
                raise RuntimeError(msg)

        stages = (Stage("a", "A", "", (self.task("one", run=flaky, where="Try again."),)),)
        ui = Recorder()
        self.engine(stages, ui).run()
        self.assertEqual((ui.finished()["error"], ui.finished()["where"]), ("no answer", "Try again."))
        self.assertIn("Traceback", (self.folder / "one.log").read_text(encoding="utf-8"))
        self.assertEqual(self.engine(stages, Recorder()).run(), "done")
        self.assertEqual(len(calls), 2)

    def test_progress_lines_of_a_child_and_of_in_process_code_become_progress_events(self):
        def spawn(_argv: list[str], _stdin: bytes | None, _writes: bool, line: Callable[[str], None]) -> int:  # noqa: FBT001  # the Spawn signature
            for text in ("starting", "progress 25%: writing super", "progress 3/4: checking", "progress: waiting"):
                line(text)
            return 0

        def child(ctx: Context) -> None:
            ctx.run(["prog"])
            print("progress 1/1: in process")  # noqa: T201  # what in-process code prints is read the same way

        ui = Recorder()
        stages = (Stage("a", "A", "", (Task("one", "One", child, "about 2 min"),)),)
        engine = Engine(INFO, stages, ui, root=self.out, env=self.env, spawn=spawn, capture=self.capture)
        self.assertEqual(engine.run(), "done")
        self.assertEqual(ui.events[0]["stages"][0]["tasks"][0]["seconds"], 120)
        self.assertEqual(
            [(e["fraction"], e["text"]) for e in ui.events if e["event"] == "progress"],
            [(0.25, "writing super"), (0.75, "checking"), (None, "waiting"), (1.0, "in process")],
        )
        # The details show the program's own lines; its progress lines go to the log file only.
        self.assertEqual([e["line"] for e in ui.events if e["event"] == "log"], ["$ prog", "starting"])
        self.assertIn("progress 25%: writing super", (self.folder / "one.log").read_text(encoding="utf-8"))

    def test_a_task_of_parts_shows_one_bar_across_them_that_never_goes_back(self):
        # Three parts: sending (1 min), building (2 min, no progress of its own) and writing (1 min).
        def spawn(_argv: list[str], _stdin: bytes | None, _writes: bool, line: Callable[[str], None]) -> int:  # noqa: FBT001  # the Spawn signature
            for text in (
                "progress part 1: sending",
                "progress 50%: sending 1 of 2",
                "progress 100%: sent",
                "progress part 2: building",
                "building pico4-base",
                "progress part 3: writing super",
                "progress 50%: writing super",
            ):
                line(text)
            return 0

        def child(ctx: Context) -> None:
            ctx.run(["prog"])
            ctx.begin_part(9, "past the last part: the last one")

        parts = (
            install.Part("Send", "about 1 min"),
            install.Part("Build", "about 2 min"),
            install.Part("Write", "about 1 min"),
        )
        ui = Recorder()
        stages = (Stage("a", "A", "", (Task("one", "One", child, "about 4 min", parts=parts),)),)
        engine = Engine(INFO, stages, ui, root=self.out, env=self.env, spawn=spawn, capture=self.capture)
        self.assertEqual(engine.run(), "done")
        planned = ui.events[0]["stages"][0]["tasks"][0]["parts"]
        self.assertEqual([(p["title"], p["share"]) for p in planned], [("Send", 0.25), ("Build", 0.5), ("Write", 0.25)])
        shown = [(e["part"], e["part_fraction"], e["fraction"]) for e in ui.events if e["event"] == "progress"]
        self.assertEqual(
            shown,
            [
                (0, None, 0.0),
                (0, 0.5, 0.125),
                (0, 1.0, 0.25),
                (1, None, 0.25),  # the build tells nothing: its part moves to and fro, the bar stays
                (2, None, 0.75),
                (2, 0.5, 0.875),
                (2, None, 0.75),
            ],
        )
        self.assertEqual([e["line"] for e in ui.events if e["event"] == "log"], ["$ prog", "building pico4-base"])
        self.assertIn("part 2: Build", (self.folder / "one.log").read_text(encoding="utf-8"))
        # A part without an estimate counts as the others' mean.
        self.assertEqual(install.part_spans((parts[0], install.Part("Unknown"))), [(0.0, 0.5), (0.5, 0.5)])

    def test_a_hidden_task_runs_in_its_place_without_a_row(self):
        # 1.17: a task that only takes an answer asked before the start: no row, no status or progress; its ask and
        # its notes still reach the window, and the state records it as any other.
        order: list[str] = []

        def asks(ctx: Context) -> None:
            order.append("asks")
            ctx.progress(0.5, "asking")
            ctx.note("kept")

        ui = Recorder()
        stages = (
            Stage(
                "a",
                "A",
                "",
                (
                    Task("hidden", "Hidden", asks, shown=False),
                    Task("shown", "Shown", lambda _ctx: order.append("shown")),
                ),
            ),
        )
        engine = Engine(INFO, stages, ui, root=self.out, env=self.env, capture=self.capture)
        self.assertEqual(engine.run(), "done")
        self.assertEqual(order, ["asks", "shown"])
        self.assertEqual([t["id"] for t in ui.events[0]["stages"][0]["tasks"]], ["shown"])
        rows = {e["task"] for e in ui.events if e["event"] in ("task", "progress")}
        self.assertEqual(rows, {"shown"})
        self.assertIn(("note", "hidden"), [(e["event"], e.get("task")) for e in ui.events])
        self.assertEqual(engine.status("hidden"), "done")

    def test_a_child_program_streams_its_lines_and_fails_with_its_error_line(self):
        def child(ctx: Context) -> None:
            ctx.run(["prog", "fail"])

        ui = Recorder()
        self.engine((Stage("a", "A", "", (Task("one", "One", child, writes=True),)),), ui).run()
        self.assertEqual(self.spawned, [(["prog", "fail"], None, True)])
        self.assertEqual(
            [e["line"] for e in ui.events if e["event"] == "log"], ["$ prog fail", "first line", "error: it broke"]
        )
        self.assertEqual(ui.finished()["error"], "it broke")
        self.assertIn("first line", (self.folder / "one.log").read_text(encoding="utf-8"))

    def test_a_declined_ask_stops_the_run(self):
        def consent(ctx: Context) -> None:
            ctx.ask(Ask("consent", "confirm", "Erase?", "It erases.", accept="Erase"))
            self.ran.append("after")

        stages = (Stage("a", "A", "", (Task("one", "One", consent), self.task("two"))),)
        ui = Recorder({"consent": {"answer": "consent", "accepted": False, "values": {}}})
        self.assertEqual(self.engine(stages, ui).run(), "stopped")
        ask = next(e for e in ui.events if e["event"] == "ask")
        self.assertEqual(
            ask,
            {
                "event": "ask",
                "id": "consent",
                "kind": "confirm",
                "title": "Erase?",
                "text": "It erases.",
                "fields": [],
                "accept": "Erase",
                "decline": "Cancel",
                "consent": "",
            },
        )
        self.assertEqual(self.ran, [])
        self.assertEqual(ui.finished()["status"], "stopped")
        self.assertEqual(ui.statuses()[-1], ("one", "pending"))
        self.assertNotIn("one", json.loads((self.folder / "state.json").read_text())["tasks"])

    def test_no_answer_stops_too(self):
        stages = (Stage("a", "A", "", (Task("one", "One", lambda ctx: ctx.ask(Ask("x", "action", "Plug in", ""))),)),)  # ty: ignore[invalid-argument-type]  # the ask's values are dropped
        self.assertEqual(self.engine(stages, Recorder()).run(), "stopped")

    def test_secrets_never_leave_the_engine(self):
        form = Ask("wifi", "form", "Wi-Fi", "", (Field("ssid", "Network"), Field("password", "Password", secret=True)))
        refused = []

        def task(ctx: Context) -> None:
            values = ctx.ask(form)
            ctx.log(f"the password is {values['password']}")
            ctx.note(f"note {values['password']}")
            ctx.progress(None, values["password"])
            for attempt in (
                lambda: ctx.run(["prog", "--psk", values["password"]]),
                lambda: ctx.output(["prog", values["password"]]),
                lambda: ctx.set_setting("EXAMPLE_SERIAL", values["password"]),
            ):
                try:
                    attempt()
                except Failed as exc:  # each attempt is refused on its own
                    refused.append(str(exc))
            ctx.run(["prog", "write"], stdin=values["password"].encode())
            msg = f"failed with {values['password']}"
            raise Failed(msg, f"where {values['password']}")

        ui = Recorder({"wifi": {"answer": "wifi", "accepted": True, "values": {"ssid": "home", "password": SECRET}}})
        self.engine((Stage("a", "A", "", (Task("one", "One", task),)),), ui).run()
        self.assertEqual(len(refused), 3)
        self.assertEqual(self.spawned, [(["prog", "write"], SECRET.encode(), False)])  # on stdin only
        text = json.dumps(ui.events)
        self.assertNotIn(SECRET, text)
        self.assertIn(install.MASK, ui.finished()["error"])
        for path in self.folder.iterdir():
            self.assertNotIn(SECRET, path.read_text(encoding="utf-8"), path.name)
        self.assertFalse(self.env.exists())

    def test_a_required_field_is_asked_again(self):
        answers = iter([{"accepted": True, "values": {"name": " "}}, {"accepted": True, "values": {"name": "x"}}])
        got = []

        class Script(Recorder):
            def answer(self, ask: Ask) -> dict | None:  # noqa: ARG002  # Recorder.answer's signature
                return next(answers)

        ui = Script()
        form = Ask("f", "form", "Name", "", (Field("name", "Name"),))
        self.engine((Stage("a", "A", "", (Task("one", "One", lambda ctx: got.append(ctx.ask(form))),)),), ui).run()
        self.assertEqual(got, [{"name": "x"}])
        self.assertEqual(sum(e["event"] == "ask" for e in ui.events), 2)

    def test_a_choice_is_a_checkbox_never_needed_and_a_yes_or_no_in_a_terminal(self):
        form = Ask("o", "form", "Option", "", (Field("keep", "Keep it", choice=True),))
        field = form.event()["fields"][0]
        self.assertTrue(field["choice"])
        self.assertTrue(field["optional"])  # unticked is an answer
        got = []
        self.engine(
            (Stage("a", "A", "", (Task("one", "One", lambda ctx: got.append(ctx.ask(form))),)),),
            Recorder({"o": {"accepted": True, "values": {}}}),
        ).run()
        self.assertEqual(got, [{"keep": ""}])  # unticked: no answer needed
        for typed, value in (("yes", "1"), ("y", "1"), ("", ""), ("no", "")):
            ui = install.TextUI(io.StringIO(), lambda _p, typed=typed: typed)
            self.assertEqual(ui.answer(form), {"accepted": True, "values": {"keep": value}}, typed)

    def test_settings_go_to_env_and_are_read_back(self):
        def task(ctx: Context) -> None:
            ctx.set_setting("EXAMPLE_SERIAL", "S1")
            self.ran.append(ctx.settings(Example).serial)

        self.engine((Stage("a", "A", "", (Task("one", "One", task),)),), Recorder()).run()
        self.assertEqual(self.ran, ["S1"])
        self.assertIn("EXAMPLE_SERIAL=S1", self.env.read_text(encoding="utf-8"))

    def test_in_process_output_becomes_log_lines(self):
        def task(_ctx: Context) -> None:
            print("printed")  # noqa: T201  # what the engine turns into log lines
            print("to stderr", file=sys.stderr)  # noqa: T201  # what the engine turns into log lines

        ui = Recorder()
        self.engine((Stage("a", "A", "", (Task("one", "One", task),)),), ui).run()
        self.assertEqual([e["line"] for e in ui.events if e["event"] == "log"], ["printed", "to stderr"])

    def test_the_plan_tells_how_and_when_the_last_run_ended(self):
        def broke(_ctx: Context) -> None:
            msg = "it broke"
            raise install.Failed(msg, "Nothing changed.")

        def earlier() -> dict:
            ui = Recorder()
            self.engine(self.plan(), ui).show_plan()
            return next(e for e in ui.events if e["event"] == "earlier")

        ui = Recorder()
        self.engine(self.plan(), ui).show_plan()
        self.assertNotIn("earlier", ui.kinds())  # no run yet
        self.assertEqual(self.engine(self.plan(run=broke), Recorder()).run(), "failed")
        last = earlier()
        self.assertEqual(
            {k: last[k] for k in ("status", "task", "error", "where")},
            {"status": "failed", "task": "three", "error": "it broke", "where": "Nothing changed."},
        )
        self.assertRegex(last["at"], r"^\d{4}-\d\d-\d\dT")
        # Under way, the record says so: a run cut off (the computer went down) shows as one the next time.
        seen: list[str] = []
        state = self.folder / "state.json"
        peek = self.task("three", run=lambda _c: seen.append(json.loads(state.read_text())["last"]["status"]))
        stages = (*self.plan()[:1], Stage("b", "Stage B", "", (peek,)))
        self.assertEqual(self.engine(stages, Recorder()).run(), "done")
        self.assertEqual(seen, ["running"])
        self.assertEqual((earlier()["status"], earlier()["task"]), ("done", None))
        # A run refused before it read the state leaves the record as it was.
        before = state.read_text()
        lock = install.Lock(self.out / "lock")
        self.assertTrue(lock.acquire())
        try:
            self.assertEqual(self.engine(self.plan(), Recorder()).run(), "failed")
        finally:
            lock.release()
        self.assertEqual(state.read_text(), before)

    def test_restart_forgets_from_a_stage_on(self):
        self.output["there"] = False
        self.engine(self.plan(), Recorder()).run()
        self.ran.clear()
        self.engine(self.plan(), Recorder()).run("b")
        self.assertEqual(self.ran, ["two", "three"])  # "two": its check; "three": forgotten
        with self.assertRaisesRegex(ValueError, "no stage"):
            self.engine(self.plan(), Recorder()).forget("z")

    def test_a_stop_request_ends_the_run_between_tasks(self):
        def stop(ctx: Context) -> None:
            ctx.engine.request_stop()

        ui = Recorder()
        stages = (Stage("a", "A", "", (Task("one", "One", stop), self.task("two"))),)
        self.assertEqual(self.engine(stages, ui).run(), "stopped")
        self.assertEqual(self.ran, [])
        self.assertEqual(ui.statuses()[-1], ("two", "pending"))

    def test_a_stop_request_ends_a_wait_at_once(self):
        # As find() waits for the headset: until() through ctx.clock, ten minutes; the window's stop
        # arrives (the stdin thread) after the third try.
        clock = FakeClock()
        tries: list[float] = []

        def wait(ctx: Context) -> None:
            def headset() -> str:
                tries.append(clock.now)
                if len(tries) == 3:  # the try the stop comes after
                    ctx.engine.request_stop()
                msg = "no headset yet"
                raise RuntimeError(msg)

            until("the headset", 600, headset, ctx.clock)

        ui = Recorder()
        stages = (Stage("a", "A", "", (Task("find", "Find", wait), self.task("two"))),)
        engine = Engine(INFO, stages, ui, root=self.out, env=self.env, capture=self.capture, clock=clock)
        self.assertEqual(engine.run(), "stopped")
        self.assertEqual(len(tries), 3)
        self.assertLess(clock.now, 7)  # two retries of 3 s, not ten minutes
        self.assertTrue(all(s <= install.STOP_SLICE for s in clock.slept))
        self.assertEqual(self.ran, [])
        self.assertEqual(ui.statuses()[-1], ("find", "pending"))
        self.assertEqual(ui.finished()["where"], install.STOPPED_NOTHING)
        # Its own where says the headset's state when it has one.
        ui = Recorder()
        stages = (Stage("a", "A", "", (Task("find", "Find", wait, where="Nothing changed here."),)),)
        tries.clear()
        Engine(INFO, stages, ui, root=self.out, env=self.env, clock=FakeClock()).run()
        self.assertEqual(ui.finished()["where"], "Nothing changed here.")

    def test_ctrl_c_at_a_wait_stops_the_run(self):
        class Interrupted(FakeClock):
            def sleep(self, seconds: float) -> None:  # noqa: ARG002  # FakeClock.sleep's signature
                raise KeyboardInterrupt

        def wait(ctx: Context) -> None:
            ctx.clock.sleep(5)

        ui = Recorder()
        engine = Engine(
            INFO, (Stage("a", "A", "", (Task("one", "One", wait),)),), ui, root=self.out, clock=Interrupted()
        )
        self.assertEqual(engine.run(), "stopped")

    def test_after_a_stop_nothing_more_starts_in_the_task(self):
        def task(ctx: Context) -> None:
            ctx.engine.request_stop()
            ctx.output(["poll"])

        ui = Recorder()
        self.assertEqual(self.engine((Stage("a", "A", "", (Task("one", "One", task),)),), ui).run(), "stopped")
        self.assertNotIn("$ poll", (self.folder / "one.log").read_text(encoding="utf-8"))

    def test_repeated_ids_are_refused(self):
        with self.assertRaisesRegex(ValueError, "task id 'one' repeats"):
            self.engine(
                (Stage("a", "A", "", (self.task("one"),)), Stage("b", "B", "", (self.task("one"),))), Recorder()
            )


class StateLayoutTests(unittest.TestCase):
    """Each headset's state and logs in its own folder, one lock for the computer."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name) / "out" / "install"

    @staticmethod
    def stages(*ids: str) -> tuple[Stage, ...]:
        return (Stage("s", "Stage", "", tuple(Task(i, i.title(), lambda ctx: ctx.log("ran")) for i in ids)),)

    def engine(self, info: Info, stages: tuple[Stage, ...], ui: Recorder | None = None) -> Engine:
        return Engine(info, stages, ui or Recorder(), root=self.out, env=self.out / ".env")

    def test_two_headsets_keep_their_own_state_and_share_the_lock(self):
        other = Info("other", "Other headset")
        self.assertEqual(self.engine(INFO, self.stages("one")).run(), "done")
        self.assertEqual(self.engine(other, self.stages("one", "two")).run(), "done")
        for codename, tasks in (("fake", {"one"}), ("other", {"one", "two"})):
            state = json.loads((self.out / codename / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(set(state["tasks"]), tasks)
            self.assertTrue((self.out / codename / "one.log").is_file())
        self.assertFalse((self.out / "state.json").exists())
        lock = install.Lock(self.out / "lock")  # another engine, of either headset
        self.assertTrue(lock.acquire())
        try:
            ui = Recorder()
            self.assertEqual(self.engine(other, self.stages("one"), ui).run(), "failed")
            self.assertIn("Another installer", ui.finished()["error"])
        finally:
            lock.release()


class ChildTests(unittest.TestCase):
    """The real child runner: lines streamed (carriage returns too), stdin fed, the exit status."""

    def test_spawn(self):
        with tempfile.TemporaryDirectory() as temp:
            engine = Engine(INFO, (), Recorder(), root=Path(temp))
            lines = []
            code = engine.spawn(
                [sys.executable, "-c", "import sys; print('a'); print('b\\rc'); print(sys.stdin.read()); sys.exit(3)"],
                b"from stdin",
                True,  # noqa: FBT003  # the Spawn signature
                lines.append,
            )
        self.assertEqual((code, lines), (3, ["a", "b", "c", "from stdin"]))

    def stop_in_child(self, *, writes: bool) -> tuple[str, Recorder, list[str], float]:
        """Run a task whose child prints "up", then is asked to stop; return the end, the UI, lines, seconds."""
        script = "import time; print('up', flush=True); time.sleep(%s); print('end', flush=True)"
        seen: list[str] = []

        def child(ctx: Context) -> None:
            def line(text: str) -> None:
                seen.append(text)
                if text == "up":
                    ctx.engine.request_stop()  # as the window's stop arrives

            ctx.run([sys.executable, "-c", script % (1 if writes else 60)], progress=line)
            ctx.run([sys.executable, "-c", "print('second')"])

        ui = Recorder()
        stages = (Stage("a", "A", "", (Task("one", "One", child, writes=writes, where="In fastboot."),)),)
        with tempfile.TemporaryDirectory() as temp:
            began = time.monotonic()
            end = Engine(INFO, stages, ui, root=Path(temp)).run()
            return end, ui, seen, time.monotonic() - began

    def test_a_stop_ends_a_child_that_does_not_write(self):
        end, ui, seen, seconds = self.stop_in_child(writes=False)
        self.assertEqual(end, "stopped")
        self.assertEqual(seen, ["up"])  # ended: no "end", no second child
        self.assertLess(seconds, 30)
        self.assertEqual(ui.finished()["where"], "In fastboot.")

    def test_a_child_that_writes_runs_to_its_end_then_the_run_stops(self):
        end, ui, seen, _ = self.stop_in_child(writes=True)
        self.assertEqual(end, "stopped")
        self.assertEqual(seen, ["up", "end"])  # not cut off; the second child never starts
        self.assertEqual(ui.finished()["where"], f"{install.STOPPED_WROTE} In fastboot.")
        self.assertEqual(ui.statuses()[-1], ("one", "pending"))


class ModeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def plan(self):
        def wifi(ctx: Context) -> None:
            values = ctx.ask(
                Ask(
                    "wifi",
                    "form",
                    "Wi-Fi",
                    "Optional.",
                    (Field("ssid", "Network name"), Field("password", "Password", secret=True)),
                )
            )
            ctx.log(f"network {values['ssid']}")

        def plug(ctx: Context) -> None:
            ctx.ask(Ask("plug", "action", "Plug in", "Plug it in."))

        return (
            Stage(
                "s",
                "Stage",
                "a stage",
                (Task("plug", "Plug in", plug, "a minute", writes=True), Task("wifi", "Wi-Fi", wifi)),
            ),
        )

    def test_text_mode(self):
        out, typed, hidden = io.StringIO(), iter(["", "home"]), []

        def secret(_prompt: str) -> str:
            hidden.append(1)
            return SECRET

        ui = install.TextUI(out, lambda _p: next(typed), secret)
        self.assertEqual(Engine(INFO, self.plan(), ui, root=self.folder).run(), "done")
        self.assertEqual(hidden, [1])
        self.assertNotIn(SECRET, out.getvalue())

    def test_text_mode_declines_and_ends_of_input(self):
        out = io.StringIO()
        ui = install.TextUI(out, lambda _p: "q")
        self.assertEqual(Engine(INFO, self.plan(), ui, root=self.folder).run(), "stopped")
        self.assertIn("Stopped.", out.getvalue())

        def eof(_prompt: str) -> NoReturn:
            raise EOFError

        self.assertEqual(
            Engine(INFO, self.plan(), install.TextUI(io.StringIO(), eof), root=self.folder).run(), "stopped"
        )

    def test_json_mode(self):
        lines = [
            "not json",
            json.dumps({"answer": "plug", "accepted": True, "values": {}}),
            json.dumps({"answer": "wifi", "accepted": True, "values": {"ssid": "home", "password": SECRET}}),
        ]
        read, write = os.pipe()
        os.write(write, ("\n".join(lines) + "\n").encode())
        out = io.StringIO()
        with os.fdopen(read, encoding="utf-8") as answers:  # the window keeps stdin open while the run goes on
            try:
                status = Engine(INFO, self.plan(), install.JsonUI(out, answers), root=self.folder).run()
            finally:
                os.close(write)
        self.assertEqual(status, "done")
        events = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(events[0]["event"], "plan")
        self.assertEqual([e["id"] for e in events if e["event"] == "ask"], ["plug", "wifi"])
        self.assertEqual(events[-1]["status"], "done")
        self.assertNotIn(SECRET, out.getvalue())

    def test_answers_given_before_the_start_are_not_asked_again(self):
        early = {
            "plug": {"accepted": True, "values": {}},
            "wifi": {"accepted": True, "values": {"ssid": "home", "password": SECRET}},
        }
        out = io.StringIO()
        read, write = os.pipe()  # the app keeps stdin open while the run goes on
        os.write(write, (json.dumps({"early": early}) + "\n").encode())
        with os.fdopen(read, encoding="utf-8") as inp:
            try:
                status = Engine(INFO, self.plan(), install.JsonUI(out, inp, early=True), root=self.folder).run()
            finally:
                os.close(write)
        self.assertEqual(status, "done")
        events = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([e for e in events if e["event"] == "ask"], [])  # every question was answered up front
        self.assertIn("network home", [e.get("line") for e in events])
        self.assertNotIn(SECRET, out.getvalue())
        # A question without an early answer is asked as before.
        out = io.StringIO()
        read, write = os.pipe()
        lines = [json.dumps({"early": {"plug": early["plug"]}}), json.dumps({"answer": "wifi", **early["wifi"]})]
        os.write(write, ("\n".join(lines) + "\n").encode())
        with os.fdopen(read, encoding="utf-8") as answers:
            try:
                ui = install.JsonUI(out, answers, early=True)
                self.assertEqual(Engine(INFO, self.plan(), ui, root=self.folder / "again").run(), "done")
            finally:
                os.close(write)
        asked = [json.loads(line)["id"] for line in out.getvalue().splitlines() if '"ask"' in line]
        self.assertEqual(asked, ["wifi"])

    def test_an_instruction_is_waited_out_without_an_answer(self):
        clock = FakeClock()
        seen = {"at": 30.0}

        def reset(ctx: Context) -> None:
            def there() -> str:
                if clock.now < seen["at"]:
                    msg = "not yet"
                    raise RuntimeError(msg)
                return "SERIAL"

            ctx.log(ctx.instruct_until(Ask("reset", "action", "Reset it", "Hold the button."), "adb", 60, there))

        ui = Recorder()
        engine = Engine(
            INFO, (Stage("s", "S", "", (Task("reset", "Reset", reset),)),), ui, root=self.folder, clock=clock
        )
        self.assertEqual(engine.run(), "done")
        instructs = [e for e in ui.events if e["event"] == "instruct"]
        self.assertEqual([(e["id"], bool(e.get("done"))) for e in instructs], [("reset", False), ("reset", True)])
        self.assertEqual(instructs[0]["text"], "Hold the button.")
        self.assertNotIn("ask", ui.kinds())
        self.assertIn("SERIAL", [e.get("line") for e in ui.events])

    def test_json_mode_stops_when_stdin_closes(self):
        out = io.StringIO()
        self.assertEqual(
            Engine(INFO, self.plan(), install.JsonUI(out, io.StringIO("")), root=self.folder).run(), "stopped"
        )
        self.assertEqual(json.loads(out.getvalue().splitlines()[-1])["status"], "stopped")


class Fake(Headset):
    info = INFO

    def __init__(self, stages: tuple[Stage, ...] = ()) -> None:
        self.stages = stages

    def commands(self):
        return {"x": Command("x", "")}

    def install_plan(self):
        return self.stages


class MainTests(unittest.TestCase):
    def test_plan_and_usage(self):
        from overpressure import __main__ as cli  # noqa: PLC0415  # the command line, as the other tests use it

        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            stages = (Stage("s", "Stage", "", (Task("t", "Task", lambda _ctx: None),)),)
            out = io.StringIO()
            # Through the command line, its install word to the engine; the state root is this test's folder.
            with (
                mock.patch.object(cli, "discover", return_value=Registry({"fake": Fake(stages)})),
                mock.patch.dict(cli.ON_HEADSET, {"install": functools.partial(install.main, root=folder)}),
                contextlib.redirect_stdout(out),
            ):
                self.assertEqual(cli.main(["--device", "fake", "install", "--json", "--plan"]), 0)
            events = [json.loads(line) for line in out.getvalue().splitlines()]
            self.assertEqual([e["event"] for e in events], ["plan", "task"])
            self.assertEqual(events[1]["status"], "pending")
            self.assertFalse((folder / "lock").exists())  # --plan runs nothing
            out = io.StringIO()
            self.assertEqual(install.main(Fake(), ["--json"], stdout=out, root=folder), 2)
            self.assertEqual(json.loads(out.getvalue())["status"], "failed")
            out = io.StringIO()
            self.assertEqual(install.main(Fake(stages), ["--restart", "nope"], stdout=out, root=folder), 2)
            self.assertIn("No stage 'nope'", out.getvalue())
            self.assertEqual(install.main(Fake(stages), [], stdout=io.StringIO(), root=folder), 0)


class Workflows(Fake):
    """A headset with an install, an upgrade (refused while it says why) and a restore."""

    problem = ""

    def workflows(self):
        return (
            Workflow("install", "Install", "a"),
            Workflow("upgrade", "Upgrade", "b"),
            Workflow("restore", "Restore", "c", erases=True),
        )

    def plan(self, workflow: str) -> tuple[Stage, ...]:
        return (Stage(workflow, workflow.title(), "", (Task(f"{workflow}-task", "Task", lambda ctx: ctx.log("ran")),)),)

    def workflow_problem(self, workflow: str) -> str:
        return self.problem if workflow == "upgrade" else ""


class LookingWorkflows(Workflows):
    """The same, with a check that only looks."""

    def workflows(self):
        return (*super().workflows(), Workflow("check", "Check", "d", changes=False))

    def plan(self, workflow: str) -> tuple[Stage, ...]:
        if workflow != "check":
            return super().plan(workflow)
        return (Stage("check", "Check", "", (Task("look", "Look", lambda ctx: ctx.log("looked")),)),)


class WorkflowTests(unittest.TestCase):
    """Each workflow its own plan and state; one that finishes forgets the others' progress."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name)

    def run_main(self, headset: Headset, argv: list[str]) -> tuple[int, list[dict]]:
        out = io.StringIO()
        code = install.main(headset, ["--json", *argv], stdin=io.StringIO(""), stdout=out, root=self.out)
        return code, [json.loads(line) for line in out.getvalue().splitlines()]

    def test_each_workflow_keeps_its_own_state_and_the_install_stays_where_it_was(self):
        headset = Workflows()
        code, events = self.run_main(headset, ["--workflow", "upgrade", "--plan"])
        self.assertEqual((code, events[0]["workflow"], events[0]["stages"][0]["id"]), (0, "upgrade", "upgrade"))
        engine = Engine(INFO, headset.plan("upgrade"), Recorder(), root=self.out, workflow="upgrade")
        engine.load_state()
        engine.state["tasks"]["upgrade-task"] = {"status": "failed"}
        engine.save_state()
        self.assertTrue((self.out / "fake" / "upgrade" / "state.json").is_file())
        self.assertEqual(install.main(headset, ["--workflow", "install"], stdout=io.StringIO(), root=self.out), 0)
        self.assertTrue((self.out / "fake" / "state.json").is_file())
        self.assertFalse((self.out / "fake" / "upgrade" / "state.json").exists())  # forgotten: the install finished
        self.assertEqual(install.main(headset, ["--workflow", "restore"], stdout=io.StringIO(), root=self.out), 0)
        self.assertFalse((self.out / "fake" / "state.json").exists())  # the way back forgets the install's
        self.assertTrue((self.out / "fake" / "restore" / "restore-task.log").is_file())

    def test_what_the_headset_runs_is_the_release_of_its_last_finished_install_or_upgrade(self):
        headset = Workflows()

        def finish(workflow: str, release: str) -> None:
            others = ("install", "upgrade", "restore")  # as install.main passes them
            Engine(
                INFO,
                headset.plan(workflow),
                Recorder(),
                root=self.out,
                workflow=workflow,
                others=others,
                release=release,
            ).run()

        self.assertEqual(install.installed_release("fake", self.out), "")
        finish("install", "v1.0 aaaa")
        self.assertEqual(install.installed_release("fake", self.out), "v1.0 aaaa")
        engine = Engine(INFO, headset.plan("upgrade"), Recorder(), root=self.out, workflow="upgrade", release="v1.1 b")
        engine.load_state()
        engine.state["tasks"]["upgrade-task"] = {"status": "failed"}
        engine.save_state()  # an upgrade under way: the headset still runs what the install put there
        self.assertEqual(install.installed_release("fake", self.out), "v1.0 aaaa")
        finish("upgrade", "v1.1 bbbb")
        self.assertEqual(install.installed_release("fake", self.out), "v1.1 bbbb")
        finish("restore", "v1.1 bbbb")  # back to the headset's own system: none of overpressure's
        self.assertEqual(install.installed_release("fake", self.out), "")

    def test_a_workflow_that_only_looks_runs_afresh_and_leaves_the_others_alone(self):
        headset = LookingWorkflows()
        quiet = io.StringIO
        self.assertEqual(install.main(headset, ["--workflow", "install"], stdout=quiet(), root=self.out), 0)
        record = (self.out / "fake" / "state.json").read_text(encoding="utf-8")
        self.assertIn('"completed"', record)
        for _ in range(2):
            self.assertEqual(install.main(headset, ["--workflow", "check"], stdout=quiet(), root=self.out), 0)
        # The install's record stays as it was: the headset still runs what it put there.
        self.assertEqual((self.out / "fake" / "state.json").read_text(encoding="utf-8"), record)
        self.assertNotIn("completed", json.loads((self.out / "fake" / "check" / "state.json").read_text()))
        # The window's plan probe shows it from its start, not as a finished run to continue.
        code, events = self.run_main(headset, ["--workflow", "check", "--plan"])
        self.assertEqual(code, 0)
        self.assertEqual([e["status"] for e in events if e["event"] == "task"], ["pending"])
        # Each run of the check ran its task again instead of skipping it as done.
        log = (self.out / "fake" / "check" / "look.log").read_text(encoding="utf-8")
        self.assertEqual(log.count("looked"), 2)

    def test_a_refused_or_unknown_workflow_runs_nothing(self):
        headset = Workflows()
        headset.problem = "install it first"
        code, events = self.run_main(headset, ["--workflow", "upgrade"])
        self.assertEqual((code, events[-1]["error"]), (2, "install it first"))
        self.assertEqual(self.run_main(headset, ["--workflow", "upgrade", "--plan"])[0], 0)  # its plan shows
        code, events = self.run_main(headset, ["--workflow", "nope"])
        self.assertEqual(code, 2)
        self.assertIn("install, upgrade, restore", events[-1]["error"])
        self.assertFalse((self.out / "lock").exists())
        self.assertEqual(install.upgrade(Workflows(), ["--plan"]), 0)

    def test_a_write_waits_for_enough_power(self):
        ran: list[str] = []
        stages = (
            Stage(
                "s",
                "Stage",
                "",
                (
                    Task("build", "Build", lambda _ctx: ran.append("build")),
                    Task("write", "Write", lambda _ctx: ran.append("write"), writes=True),
                ),
            ),
        )
        ui = Recorder()
        low = "This computer runs on its battery at 12 %."
        self.assertEqual(Engine(INFO, stages, ui, root=self.out, battery=lambda: low).run(), "failed")
        self.assertEqual(ran, ["build"])  # the build ran; the write did not start
        self.assertEqual(ui.finished()["error"], low)
        self.assertIn("Nothing was written", ui.finished()["where"])
        self.assertEqual(Engine(INFO, stages, Recorder(), root=self.out, battery=lambda: "").run(), "done")
        self.assertEqual(ran, ["build", "write"])


if __name__ == "__main__":
    unittest.main()

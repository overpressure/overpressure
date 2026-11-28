# SPDX-License-Identifier: Unlicense
"""overpressure.engines: the install engine as a child and the demo's, the backup jobs."""

from __future__ import annotations

import json
import sys
import time
import unittest
from unittest import mock

from overpressure import engines, install


class Driver:
    """Drive an engine as the app's server does: read its events, answer every ask, until it exits.

    STOP_AT: the task whose start stops the run, as the app's Stop does.
    """

    def __init__(self, engine: engines.DemoEngine | engines.ChildEngine, stop_at: str = "") -> None:
        self.engine, self.stop_at = engine, stop_at
        self.events: list[dict] = []
        self.asks: list[str] = []
        self.answers: list[dict] = []

    def run(self, extra: list[str], values: dict[str, str]) -> int:
        """Run once with EXTRA arguments; a form gets VALUES. Return the exit status."""
        self.events = []
        stopping = False
        self.engine.start(extra)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            kind, value = self.engine.items.get(timeout=30)
            if kind == "exit":
                return int(value)
            event = json.loads(str(value))
            self.events.append(event)
            if event["event"] == "task" and (event["task"], event["status"]) == (self.stop_at, "running"):
                stopping = True
                self.engine.stop()
            if event["event"] == "ask" and not stopping:
                self.asks.append(event["id"])
                answer = {"answer": event["id"], "accepted": True, "values": values if event["kind"] == "form" else {}}
                self.answers.append(answer)
                self.engine.send(json.dumps(answer))
        msg = "the engine did not exit"
        raise AssertionError(msg)

    def finished(self) -> dict:
        """Return the run's finished event, which must be there."""
        found = [e for e in self.events if e["event"] == "finished"]
        assert found, "no finished event"
        return found[-1]

    def status(self, task: str) -> str:
        """Return TASK's last status in this run ("pending" when it never started)."""
        found = [e["status"] for e in self.events if e["event"] == "task" and e["task"] == task]
        return found[-1] if found else "pending"


class DemoTests(unittest.TestCase):
    def test_the_demo_fails_once_then_finishes(self):
        driver = Driver(engines.DemoEngine(pace=0))
        driver.run([], {"ssid": "net", "password": "pw"})
        self.assertEqual((driver.finished()["status"], driver.finished()["task"]), ("failed", "unlock"))
        self.assertEqual(driver.asks, ["plug-in", "consent"])
        driver.run([], {"ssid": "net", "password": "pw"})
        self.assertEqual(driver.finished()["status"], "done")
        self.assertEqual(driver.asks, ["plug-in", "consent", "wifi"])
        self.assertNotIn("pw", json.dumps(driver.events))  # a form's secret never comes back

    def test_the_demos_plan_only(self):
        for recorded in (False, True):
            demo = engines.DemoEngine(pace=0, recorded=recorded)
            demo.start(["--plan"])
            events = []
            while (item := demo.items.get(timeout=30))[0] == "line":
                events.append(json.loads(str(item[1])))
            self.assertEqual(events[0]["event"], "plan")
            # The recorded demo's last run stopped (a day ago): its plan says so after the tasks.
            self.assertEqual({e["event"] for e in events[1:]}, {"task", "earlier"} if recorded else {"task"})

    def test_the_demo_starts_over_from_a_stage(self):
        demo = engines.DemoEngine(pace=0, recorded=True)
        demo.start(["--restart", "connect"])
        while (event := json.loads(str(demo.items.get(timeout=10)[1])))["event"] != "task" or event["status"] != "done":
            pass
        while event["status"] != "running":
            event = json.loads(str(demo.items.get(timeout=10)[1]))
        demo.stop()
        self.assertEqual(event["task"], "find")  # the connect stage again, the computer's stays done

    def test_a_stop_ends_a_task_that_does_not_write_at_once(self):
        driver = Driver(engines.DemoEngine(pace=0.2), stop_at="doctor")
        driver.run([], {})
        self.assertEqual(
            (driver.finished()["status"], driver.finished()["where"]), ("stopped", install.STOPPED_NOTHING)
        )
        self.assertEqual(driver.status("doctor"), "pending")  # given back, never done

    def test_a_stop_lets_a_task_that_writes_finish(self):
        driver = Driver(engines.DemoEngine(pace=0.1), stop_at="abl")
        driver.run([], {})
        self.assertEqual(driver.status("abl"), "done")  # it finished, then the run stopped
        self.assertEqual((driver.finished()["task"], driver.finished()["where"]), ("unlock", install.STOPPED_BETWEEN))

    def test_a_stop_does_not_answer_the_next_runs_first_ask(self):
        # The stop's leftover belonged to the stopped run: continuing must still ask, not take it as a decline.
        driver = Driver(engines.DemoEngine(pace=0.1), stop_at="abl")
        driver.run([], {})
        self.assertEqual(driver.finished()["status"], "stopped")
        driver.stop_at = ""
        driver.run([], {"ssid": "net", "password": "pw"})  # the demo's one failure, at unlock
        self.assertEqual((driver.finished()["status"], driver.finished()["task"]), ("failed", "unlock"))
        driver.run([], {"ssid": "net", "password": "pw"})
        self.assertEqual(driver.finished()["status"], "done")
        self.assertIn("wifi", driver.asks)

    def test_another_workflows_plan(self):
        for workflow in ("restore", "check", "rescue", "one it does not know"):
            demo = engines.DemoEngine(pace=0, workflow=workflow)
            demo.start(["--plan"])
            plan = json.loads(str(demo.items.get(timeout=10)[1]))
            self.assertEqual(plan["workflow"], workflow)
            self.assertTrue(plan["stages"])


class ChildEngineTests(unittest.TestCase):
    def test_its_command_line(self):
        self.assertEqual(
            engines.ChildEngine("phoenix").argv(["--plan"]),
            [sys.executable, "-m", "overpressure", "--device", "phoenix", "install", "--json", "--plan"],
        )
        self.assertEqual(engines.ChildEngine(None).argv([])[3:], ["install", "--json"])

    def test_lines_answers_and_the_exit_go_through_the_pipes(self):
        # A stand-in engine: one ask, then the answer it read back as a log line.
        script = (
            "import json, sys\n"
            'print(json.dumps({"event": "ask", "id": "a", "kind": "confirm", "title": "t", "text": "x"}), flush=True)\n'
            'print(json.dumps({"event": "log", "line": sys.stdin.readline().strip()}), flush=True)\n'
            'print(json.dumps({"event": "finished", "status": "done"}), flush=True)\n'
        )
        engine = engines.ChildEngine(None)
        with mock.patch.object(engines.ChildEngine, "argv", return_value=[sys.executable, "-c", script]):
            driver = Driver(engine)
            code = driver.run([], {})
        self.assertEqual(code, 0)
        self.assertEqual(driver.finished()["status"], "done")
        echoed = next(e for e in driver.events if e["event"] == "log")
        self.assertEqual(json.loads(echoed["line"]), {"answer": "a", "accepted": True, "values": {}})

    def test_stop_closes_its_stdin(self):
        script = "import sys\nsys.stdin.read()\nprint('stopped')\n"
        engine = engines.ChildEngine(None)
        with mock.patch.object(engines.ChildEngine, "argv", return_value=[sys.executable, "-c", script]):
            engine.start([])
        engine.stop()
        self.assertEqual(engine.items.get(timeout=30), ("line", "stopped\n"))
        self.assertEqual(engine.items.get(timeout=30), ("exit", 0))
        engine.end()  # it has exited: nothing to end


class BackupJobTests(unittest.TestCase):
    def test_its_command_lines(self):
        self.assertEqual(
            engines.BackupJob("x", "export", "out.tar").argv[3:], ["--device", "x", "backup", "export", "out.tar"]
        )
        self.assertEqual(
            engines.BackupJob("x", "export", "out.tar", name="stock-2").argv[3:],
            ["--device", "x", "backup", "export", "--name", "stock-2", "out.tar"],
        )
        self.assertEqual(
            engines.BackupJob("x", "use", "stock-2").argv[3:], ["--device", "x", "backup", "use", "stock-2"]
        )
        self.assertEqual(engines.BackupJob("x", "logs", "l.zip").argv[3:], ["--device", "x", "support-bundle", "l.zip"])

    def test_it_reads_its_lines_its_progress_and_its_error(self):
        job = engines.BackupJob("x", "export", "out.tar")
        script = (
            "import sys; print('Exporting a (1 of 1)'); print('progress 12.5%: Exporting a (1 of 1)'); "
            "print('error: the disk is full', file=sys.stderr); sys.exit(1)"
        )
        job.argv = [sys.executable, "-c", script]
        job.start()
        deadline = time.monotonic() + 20
        while job.code is None:
            job.receive()
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)
        self.assertFalse(job.running)
        self.assertEqual(job.fraction, 0.125)  # a progress line is no line of its own
        self.assertEqual((job.code, job.error()), (1, "the disk is full"))

    def test_the_demos_jobs_run_nothing(self):
        for action, last in (("import", "Imported: in.tar"), ("use", "in.tar is your way back now.")):
            demo = engines.DemoBackupJob("x", action, "in.tar", pace=0)
            demo.start()
            deadline = time.monotonic() + 20
            while demo.code is None:
                demo.receive()
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)
            self.assertEqual((demo.code, demo.last()), (0, last))


if __name__ == "__main__":
    unittest.main()

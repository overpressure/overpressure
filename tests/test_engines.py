# SPDX-License-Identifier: Unlicense
"""overpressure.engines: the install engine as a child and the demo's, the backup jobs."""

from __future__ import annotations

import json
import sys
import time
import unittest
from unittest import mock

from overpressure import engines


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


if __name__ == "__main__":
    unittest.main()

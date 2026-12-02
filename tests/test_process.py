# SPDX-License-Identifier: Unlicense
"""The host tools' children read no stdin of this process's unless they are given one."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from overpressure import android, fastboot, process, version


def finished(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess:
    """Stand in for subprocess.run: a child that wrote ok and ended."""
    return subprocess.CompletedProcess([], 0, b"ok", b"")


class ChildStdinTests(unittest.TestCase):
    """On Windows a child that inherits the installer's answer pipe, with a read pending, waits behind it for good.

    The window's engine reads its answers from a pipe on a thread; ssh, started in the engine's own process
    (the installer's waits), inherited it and never answered.
    """

    def test_run_gives_a_child_no_stdin_unless_asked(self):
        with mock.patch.object(subprocess, "run", side_effect=finished) as run:
            process.run(["tool"])
            self.assertIs(run.call_args.kwargs["stdin"], subprocess.DEVNULL)
            process.run(["tool"], stdin=subprocess.PIPE)
            self.assertIs(run.call_args.kwargs["stdin"], subprocess.PIPE)

    def test_adb_and_fastboot_read_no_stdin(self):
        text = subprocess.CompletedProcess([], 0, "ok", "")
        with mock.patch.object(subprocess, "run", return_value=text) as run:
            android.run(["adb", "devices"])
            self.assertIs(run.call_args.kwargs["stdin"], subprocess.DEVNULL)
        with mock.patch.object(subprocess, "run", side_effect=finished) as run:
            fastboot.run(["fastboot", "devices"], 10)
            self.assertIs(run.call_args.kwargs["stdin"], subprocess.DEVNULL)

    def test_every_child_names_its_stdin(self):
        """Each subprocess call in the package says what its child reads; only the container's shell reads ours."""
        interactive = {("linux.py", "main")}  # `container shell`: the owner types into it
        unnamed = []
        for path in sorted((Path(process.__file__).parent).rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for function in ast.walk(tree):
                if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                    continue
                for call in ast.walk(function):
                    if not (
                        isinstance(call, ast.Call)
                        and isinstance(call.func, ast.Attribute)
                        and isinstance(call.func.value, ast.Name)
                        and call.func.value.id == "subprocess"
                        and call.func.attr in {"run", "Popen", "call", "check_call", "check_output"}
                    ):
                        continue
                    words = {keyword.arg for keyword in call.keywords}
                    if not words & {"stdin", "input", None} and (path.name, function.name) not in interactive:
                        unnamed.append(f"{path.name}:{call.lineno} in {function.name}")
        self.assertEqual(sorted(set(unnamed)), [])

    def test_git_reads_no_stdin_of_the_engines(self):
        """The engine's answer pipe, with a thread reading it, does not hold git up (the carry-over's version)."""
        child = (
            "import sys, threading, tempfile\n"
            "threading.Thread(target=sys.stdin.read, daemon=True).start()\n"
            "from pathlib import Path\n"
            "from overpressure import version\n"
            "with tempfile.TemporaryDirectory() as folder:\n"
            "    print(repr(version.commit(Path(folder))))\n"
        )
        # On Windows the git that hung is Git for Windows' wrapper, Git\cmd\git.exe: first on PATH where it is.
        wrapper = Path(os.environ.get("PROGRAMFILES", "C:/Program Files"), "Git", "cmd")
        path = os.pathsep.join([str(wrapper), os.environ.get("PATH", "")]) if (wrapper / "git.exe").is_file() else None
        with subprocess.Popen(  # noqa: S603  # this Python, a fixed script
            [sys.executable, "-c", child],
            cwd=Path(process.__file__).parents[1],
            env={**os.environ, "PATH": path} if path else None,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        ) as proc:
            try:
                out, _ = proc.communicate(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
                self.fail("git waited behind the engine's stdin")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("'", out)

    def test_a_git_that_does_not_answer_ends_at_its_timeout(self):
        """A wrapper's real git that keeps the output open after the timeout does not keep the caller waiting."""
        real = "import time; time.sleep(30)"
        wrapper = f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {real!r}]); time.sleep(30)"
        start = time.monotonic()
        with (
            mock.patch.object(version, "GIT", [sys.executable, "-c", wrapper, "git"]),
            mock.patch.object(version, "GIT_SECONDS", 1),
        ):
            self.assertEqual(version.commit(Path(tempfile.gettempdir())), "")
        self.assertLess(time.monotonic() - start, 15)


class StreamedRunTests(unittest.TestCase):
    """A long program's lines reach the caller as they come, and its log is still written whole."""

    def test_each_line_is_handed_on_and_the_log_kept(self):
        script = "import sys; print('progress 50.0%: half', flush=True); print('detail'); sys.exit(3)"
        seen: list[str] = []
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "run.log"
            with self.assertRaisesRegex(process.CommandFailed, r"failed \(3\); see run\.log"):
                process.run([sys.executable, "-c", script], 60, log=log, on_line=seen.append)
            self.assertEqual(seen, ["progress 50.0%: half", "detail"])
            self.assertEqual(log.read_bytes().decode().splitlines(), ["progress 50.0%: half", "detail"])
            done = process.run([sys.executable, "-c", script], 60, check=False, on_line=seen.append)
        self.assertEqual(done.splitlines(), ["progress 50.0%: half", "detail"])


if __name__ == "__main__":
    unittest.main()

# SPDX-License-Identifier: Unlicense
"""The workflows' pins agree: CI runs the uv the app is bundled with, and every copy of a tool's pin is the same."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
#: overpressure's own workflows and the headsets' shared ones (headset-ci.yml, headset-release.yml).
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))


def found(pattern: str) -> dict[str, set[str]]:
    """Return what @p pattern's group finds, in each workflow that has it."""
    hits = {}
    for workflow in WORKFLOWS:
        values = set(re.findall(pattern, workflow.read_text(encoding="utf-8"), re.MULTILINE))
        if values:
            hits[workflow.name] = values
    return hits


def bundled_uv() -> set[str]:
    """Return the uv version the app's bundle pins (scripts/bundle-app.py)."""
    text = (ROOT / "scripts" / "bundle-app.py").read_text(encoding="utf-8")
    return set(re.findall(r'^UV_VERSION = "([0-9.]+)"$', text, re.MULTILINE))


class WorkflowPinTests(unittest.TestCase):
    def test_ci_runs_the_uv_the_app_is_bundled_with(self):
        owners = bundled_uv()
        self.assertEqual(len(owners), 1, "scripts/bundle-app.py pins no uv")
        # Each setup-uv step names its version on the line after its with:.
        versions = found(r'astral-sh/setup-uv@[0-9a-f]{40}[^\n]*\n\s+with:\n\s+version: "([0-9.]+)"')
        steps = found(r"(astral-sh/setup-uv@[0-9a-f]{40})")
        self.assertEqual(set(versions), set(steps), "a setup-uv step without its version")
        for name, values in versions.items():
            with self.subTest(name):
                self.assertEqual(values, owners)

    def test_every_workflow_pins_the_same_setup_uv_and_actionlint(self):
        for pattern in (r"astral-sh/setup-uv@([0-9a-f]{40})", r"^\s+SHA256: ([0-9a-f]{64})$"):
            pins = set().union(*found(pattern).values())
            with self.subTest(pattern):
                self.assertEqual(len(pins), 1, f"different pins: {sorted(pins)}")


if __name__ == "__main__":
    unittest.main()

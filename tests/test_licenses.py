# SPDX-License-Identifier: Unlicense
"""SPDX headers: every tracked source file names its license at its top, the one its path expects."""

from __future__ import annotations

import re
import shutil
import subprocess
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

#: Path prefix (a folder or one file) -> the SPDX identifiers allowed there; the longest prefix decides.
LICENSES = {
    "": {"Unlicense"},
}

SOURCE_SUFFIXES = {".c", ".cpp", ".dts", ".frag", ".h", ".hpp", ".ps1", ".py", ".sh", ".vert"}

#: A shebang, a copyright line and the identifier: nothing further down counts as a header.
HEADER_LINES = 3

_SPDX = re.compile(rb"SPDX-License-Identifier:\s*(\S+)")


def spdx_id(data: bytes) -> str | None:
    """Return the identifier in @p data's header, or None."""
    for line in data.splitlines()[:HEADER_LINES]:
        match = _SPDX.search(line)
        if match:
            return match.group(1).decode()
    return None


def allowed(path: str) -> set[str]:
    """Return the identifiers allowed for the repository path @p path."""
    return LICENSES[max((prefix for prefix in LICENSES if path.startswith(prefix)), key=len)]


def is_source(path: str, data: bytes) -> bool:
    """Whether the rule covers @p path. Scripts in the images often have no suffix, only a shebang."""
    return Path(path).suffix in SOURCE_SUFFIXES or data.startswith(b"#!")


def tracked() -> list[str]:
    """Return the tracked files; skip the test where git or the repository's history is not there."""
    git = shutil.which("git")
    if git is None:
        msg = "no git"
        raise unittest.SkipTest(msg)
    result = subprocess.run(  # noqa: S603  # git from PATH with fixed arguments
        [git, "ls-files", "-z"], cwd=REPO, capture_output=True, timeout=60, check=False
    )
    if result.returncode != 0:
        msg = "not a git repository"
        raise unittest.SkipTest(msg)
    return [name for name in result.stdout.decode().split("\0") if name and (REPO / name).is_file()]


class RepositoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.sources = {}
        for path in tracked():
            data = (REPO / path).read_bytes()
            if is_source(path, data):
                cls.sources[path] = data

    def test_every_source_file_carries_the_expected_header(self):
        # The rule sees a source by its suffix and a script by its shebang alone; a text file it leaves.
        self.assertLessEqual({"overpressure/tools.py", "overpressure/runtime/init"}, self.sources.keys())
        self.assertNotIn("README.md", self.sources)
        wrong = {path: spdx_id(data) for path, data in self.sources.items() if spdx_id(data) not in allowed(path)}
        self.assertEqual(wrong, {})

    def test_a_shebang_stays_on_the_first_line(self):
        wrong = [path for path, data in self.sources.items() if b"#!" in {line[:2] for line in data.splitlines()[1:2]}]
        self.assertEqual(wrong, [])


if __name__ == "__main__":
    unittest.main()
